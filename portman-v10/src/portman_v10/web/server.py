"""Serverseitige lokale Weboberfläche für den vorhandenen V10-Importworkflow."""
from collections import Counter
from datetime import date, datetime, timedelta
from io import BytesIO
import json
import hmac
import mimetypes
import os
from pathlib import Path
from types import SimpleNamespace
import re
import secrets
from dataclasses import replace as dataclass_replace
import csv
import io
import sqlite3
import subprocess
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask import Flask, Response, abort, current_app, flash, g, has_request_context, jsonify, make_response, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from portman_v10.application.price_development import PERIODS as DEVELOPMENT_PERIODS
from portman_v10.application.card_settlement import card_numbers
from portman_v10.application.contracts import (
    ApplicationError, BackgroundService, BackgroundSettingsInput, CashFlowClassificationInput, CommitImport, ConflictDecision, DepotCashAccountLinkInput, DocumentUpload, ErrorCode, ExecuteRollback, ImportStart, InstrumentInput,
    ResolveUnknownQuantities, RollbackSelection, Search, TransactionPage, UnknownQuantityEntry,
)
from portman_v10.domain.values import ExactValue, canonical_decimal
from portman_v10.application.contracts import AssignCashFlowCategory, CashFlowCategoryRuleInput
from portman_v10.application.contracts import ClearCashFlowClassificationInput
from portman_v10.application.contracts import STATEMENT_CASH_HANDLERS, TRANSFER_PAIR_WINDOW_DAYS
from portman_v10.application.contracts import AssignDocument, DismissDocumentAssignment, ReleaseDocumentAssignments
from portman_v10.application.contracts import BaseRateInput, FundCharacteristicInput, LEGAL_PARTIAL_EXEMPTION_RATES
from portman_v10.application.contracts import ManualTradeAmountInput
from portman_v10.application.contracts import TaxInstitutionSettingInput, LossPotOpeningInput
from decimal import Decimal
from portman_v10.infrastructure.import_workflow import PENDING_REVERSAL_ORIGINAL_MESSAGE, ImportWorkflow, INCOME_TEXT_MATCH_MESSAGE
from portman_v10.domain.identifiers import wkn_from_german_isin
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.openfigi import FigiLookup, lookup_enabled
from portman_v10.application.dashboard_cash import CashTerms
from portman_v10.application.online_banking import OnlineBankingError, PROVIDERS
from portman_v10.application.transfer_matching import ambiguous_transfer_plan
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.accounts import (
    CASH_FORM_TYPES, EXTRA_IDENTIFIER_TYPES, POSITION_FORM_TYPES, SUBTYPE_LABELS, AccountForm, AccountFormError, account_groups, account_input_from_form, account_rows, form_from_account, form_from_request, reference_options,
)
from portman_v10.web.instruments import (
    INSTRUMENT_TYPE_LABELS, InstrumentForm, InstrumentFormError, form_from_instrument, instrument_input_from_form, safe_return_path,
)
from portman_v10.web.bank_codes import BANK_CODE_FILE, BankCodeDirectory, compact_iban, german_bank_code, iban_checksum_valid, import_bank_name
from portman_v10.application.portfolio_analysis import with_slots
from portman_v10.web.logos import BankLogoCache, LogoCache, bank_logo_key, builtin_logo, logos_enabled, normalize_isin
from portman_v10.web.openings import OpeningFormError as FilterInputError
from portman_v10.web.transactions import (
    COMPLETENESS_LABELS, COMPLETENESS_TONES, KIND_LABELS, filter_from_args, search_from_filter, short_description,
)
from portman_v10.web.transactions import completeness_details
from portman_v10.web.tax import TaxFormError, parse_year as parse_tax_year
from portman_v10.web.tax import order_input_from_form as exemption_order_input, subject_input_from_form as tax_subject_input
from portman_v10.web.instruments import form_from_request as instrument_form_from_request
from portman_v10.web.openings import OpeningFormError, opening_input_from_form
from portman_v10.web.docs import (
    apply_ticks, checklist_items, find_doc, german_date, linked_doc, list_docs, load_ticks, render_markdown, save_ticks, sort_tasks,
)
from portman_v10.web.performance import (BRIDGE_EXPORT_HEADER, GRANULARITIES as GRANULARITY_LABELS, INCOME_PAYMENT_MODES,
                                         PAYMENT_MODES as PAYMENT_MODE_LABELS, bridge_export_rows, bridge_view, payments_view,
                                         period_presets)
from portman_v10.web.labels import component_label
from portman_v10.web import neu as neu_view
from portman_v10.web.capital_actions import (CAPITAL_ACTION_FIELDS, KIND_LABELS as CAPITAL_ACTION_KIND_LABELS,
                                             capital_action_input_from_form, capital_action_rows, document_action_rows)
from portman_v10.web.realized import realized_view
from portman_v10.web.cash_bookings import (
    CASH_BOOKING_FIELDS, DIRECTION_LABELS as CASH_DIRECTION_LABELS, cash_booking_input_from_form, cash_booking_rows,
)
from portman_v10.web.deliveries import DELIVERY_FIELDS, KIND_LABELS as DELIVERY_KIND_LABELS, delivery_input_from_form, delivery_rows
from portman_v10.web.overview import STEPS, parse_anchor, shift
from portman_v10.web.opening_history import register_opening_history
from portman_v10.web.statement_gaps import gap_views
from portman_v10.web.holdings import line_view, parse_as_of

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 64 * 1024
MAX_BATCH_FILES = 200
MAX_FORM_FIELD_BYTES = 1024 * 1024
PACKAGE_ROOT = Path(__file__).resolve().parents[3]
REJECTED_IMPORT_DOC = "Abgelehnte-Belege-ohne-Parser.html"
STATUS_LABELS = {
    "queued": "Wartet",
    "running": "Wird verarbeitet",
    "needs_review": "Prüfung nötig",
    "completed": "Abgeschlossen",
    "failed": "Fehlgeschlagen",
    "cancelled": "Abgebrochen/verworfen",
    "parsed": "Verarbeitet",
    "information": "Nur Information",
    "unsupported": "Nicht unterstützt",
    "duplicate_file": "Identischer Dateiinhalt",
}
# Farbton der Status-Abzeichen; unbekannte Codes bleiben neutral.
STATUS_TONES = {
    "committed": "ok", "completed": "ok", "parsed": "ok", "complete_candidate": "ok", "active": "ok",
    "preview": "info", "started": "info", "queued": "info", "running": "info", "information": "info",
    "needs_review": "warn", "unsupported": "warn",
    "failed": "danger", "error": "danger",
    "cancelled": "muted", "rolled_back": "muted", "duplicate_file": "muted", "inactive": "muted",
}

TER_STATUS = {
    "saved": "TER gespeichert.", "cleared": "TER entfernt (unbekannt).",
    "invalid": "TER nicht gespeichert: bitte eine Zahl zwischen 0 und 100 in Prozent angeben, z. B. 0,20.",
    "stale": "TER nicht gespeichert: Das Wertpapier wurde inzwischen geändert; bitte erneut eingeben.",
}


def status_tone(code: str | None) -> str:
    return STATUS_TONES.get(code or "", "neutral")


def initials(name: str | None) -> str:
    """Zwei Zeichen als Ersatz für ein fehlendes Logo, z. B. „iShares Core MSCI“ → „IC“."""
    words = [word for word in "".join(ch if ch.isalnum() else " " for ch in (name or "")).split() if word]
    if not words:
        return "?"
    letters = words[0][:2] if len(words) == 1 else words[0][0] + words[1][0]
    return letters.upper()


def amount_tone(text: str | None) -> str:
    """Vorzeichen eines kanonischen Dezimaltexts für die Farbe; unbekannt bleibt neutral."""
    if not text or text == "Unbekannt":
        return ""
    if text.startswith("-"):
        return "negative"
    return "" if text.strip("0.") == "" else "positive"


# „Zuletzt importiert“ liest nur die neuesten Importe; offene Importe zählt der Kern (ImportPage.open_count, V10-47).
RECENT_IMPORT_WINDOW = 5
# V10-71: Zähler nur abfragen, wenn der Anwendungsvertrag das Feld kennt; sonst kein Zusatzaufruf je Seite.
TRANSACTION_COUNT_AVAILABLE = "total_count" in getattr(TransactionPage, "__dataclass_fields__", {})
INSTRUMENT_ACTIVITY_PAGE_SIZE = 50
# Kleine Listen (Importe, Aktivitäten je Wertpapier, Depot-Zeitleiste) vollständig laden, damit die Spaltensortierung
# im Browser alle Zeilen erfasst. Darüber bleibt das seitenweise Nachladen über den Kerncursor erhalten.
FULL_LIST_LIMIT = 1000


def load_full_list(fetch, cursor, page_size):
    """Holt Seiten über den Kerncursor bis zum Ende oder bis FULL_LIST_LIMIT; liefert (Einträge, letzte Seite).

    Ändern sich die Daten zwischen zwei Seiten, meldet der Kern STALE_REVISION wie beim Nachladen."""
    page = fetch(cursor, page_size)
    items = list(page.items)
    while page.next_cursor and len(items) < FULL_LIST_LIMIT:
        page = fetch(page.next_cursor, page_size)
        items.extend(page.items)
    return tuple(items), page
HISTORY_PAGE_SIZE = 100  # Änderungstage je Seite im Bestandsverlauf (V10-69)  # Wertpapierseite zeigt die neuesten Buchungen; alle über „Alle Buchungen“

IMPORT_STATUS_LABELS = {
    "started": "Gestartet",
    "preview": "Vorschau, nicht übernommen",
    "committed": "Übernommen",
    "cancelled": "Abgebrochen/verworfen",
    "failed": "Fehlgeschlagen",
    "rolled_back": "Zurückgenommen",
}
# Nur abgeschlossene Importe ohne Buchungswirkung sind löschbar; der Kern prüft den Status erneut.
DELETABLE_IMPORT_STATUSES = frozenset({"cancelled", "failed", "rolled_back"})
# Diese Kandidaten überspringt SQLiteStore.commit_import; alle übrigen brauchen eine Entscheidung.
NO_DECISION_STATUSES = frozenset({"information", "error", "duplicate_file"})
# Nicht freigegebene Vorgangstypen kann commit_import nicht buchen; sie lassen sich nur ignorieren.
STALE_PREVIEW_TEXT = ("Seit dieser Vorschau wurde der Datenbestand geändert, zum Beispiel durch eine andere Übernahme, "
                      "eine Rücknahme oder gepflegte Konten bzw. Instrumente. Zum Schutz vor Dubletten und falschen "
                      "Zuordnungen bitte die Vorschau mit aktuellem Datenstand neu erstellen")
IGNORE_ONLY_STATUSES = frozenset({"needs_review"})
ASSIGNMENT_LABELS = {
    "exact_identifier": "Exakte Kennung",
    "user_hint": "Vorgabe",
    "depot_reference": "Referenzkonto des Depots",
    "unresolved": "Zuordnung offen",
    "conflict": "Widerspruch prüfen",
}


def _duration_text(seconds: int | None) -> str:
    """Anzeige der Einlesedauer: „53 s“, „2 min 05 s“, „1 h 02 min“; unbekannt bleibt leer."""
    if seconds is None:
        return ""
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {rest:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def _git_value(*arguments: str) -> str:
    try:
        return subprocess.run(
            ["git", *arguments], cwd=PACKAGE_ROOT, check=True, capture_output=True, text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unbekannt"


def _request_memo(kind: str, key, load):
    """Performance 14. November 2026: unveränderliche Stammdaten-/Buchungsabrufe je Anfrage nur einmal laden.

    Die Prüfseite fragte sonst für hunderte Kandidaten dieselben Konten, Instrumente und Zielvorgänge einzeln ab
    (jede Abfrage mit eigener Datenbankverbindung). Außerhalb einer Anfrage wird nicht zwischengespeichert."""
    if not has_request_context():
        return load()
    memo = g.setdefault("lookup_memo", {})
    slot = (kind, key)
    if slot not in memo:
        try:
            memo[slot] = (True, load())
        except ApplicationError as error:
            memo[slot] = (False, error)
    ok, value = memo[slot]
    if not ok:
        raise value
    return value


def _account_label(workflow: ImportWorkflow, account_id: str | None) -> str:
    if not account_id:
        return "Zuordnung offen"
    try:
        account = _request_memo("account", account_id, lambda: workflow.get_account(account_id))
    except ApplicationError:
        return "Konto nicht verfügbar"
    return account.name


DEPOT_HOLDING_STATUS_LABELS = {
    "reported": "Bankbestand (belegt)",
    "calculated": "berechnet",
    "bookings_only": "nur Buchungen",
    "unknown": "unbekannt",
}


def _quantity_text(value) -> str:
    """Exakte Mengen aus Anwendungsergebnissen anzeigen; fehlend bleibt unbekannt."""
    if value is None:
        return "Unbekannt"
    if isinstance(getattr(value, "text", None), str):
        return value.text
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator == 1:
        return value.display(max(twos, fives))
    return f"{value.numerator}/{value.denominator}"


def _link_target_ids(item) -> tuple[str, ...]:
    """Alle möglichen Zielvorgänge aus den Konflikten, in Kernreihenfolge, ohne Doppelte."""
    return tuple(dict.fromkeys(value.related_event_id for value in item.conflicts if value.related_event_id))


def _link_targets(workflow: ImportWorkflow, item):
    """V10-51: Zielvorgänge zur ausdrücklichen Auswahl; Anzeige aus get_transaction, ohne eigene Trefferregel.

    Performance 14. November 2026: Die Vorschau enthält die Zusammenfassung der Ziele bereits (Dublettenprüfung);
    nur ältere Vorschauen ohne Beschreibung laden das Ziel einzeln nach."""
    prepared = {target.event_id: target for target in getattr(item, "link_targets", ()) if target.description is not None}
    targets = []
    for event_id in _link_target_ids(item):
        label = f"Vorgang {event_id[:8]}"
        if event_id in prepared:
            summary = prepared[event_id]
        else:
            try:
                summary = _request_memo("transaction", event_id, lambda: workflow.get_transaction(event_id)).summary
            except (ApplicationError, AttributeError):
                summary = None
        if summary is not None:
            amount = f"{summary.amount.text} {summary.currency}" if summary.amount is not None and summary.currency else "Betrag siehe Details"
            label = " · ".join(value for value in (
                summary.booking_date.isoformat(), KIND_LABELS.get(summary.kind, summary.kind), amount,
                short_description(summary.description, summary.kind)[0]) if value)
        targets.append({"event_id": event_id, "label": label})
    return tuple(targets)


def _instrument_summaries(workflow: ImportWorkflow, item):
    references = dict(item.references)
    parsed_isin = references.get("security_isin")
    parsed_wkn = references.get("security_wkn")
    summaries = []
    seen = set()
    for movement in item.movements:
        if movement.movement_type != "quantity":
            continue
        master = None
        if movement.instrument_id:
            try:
                instrument_id = movement.instrument_id
                master = _request_memo("instrument", instrument_id, lambda: workflow.get_instrument(instrument_id))
            except ApplicationError:
                master = None
        name = movement.instrument_name or (master.name if master else None)
        identifier = parsed_isin or parsed_wkn or (master.isin or master.wkn if master else None)
        identifier_type = "ISIN" if parsed_isin or (master and master.isin and not parsed_wkn) else "WKN"
        if name and identifier:
            label = f"{name} — {identifier_type} {identifier}"
        elif name:
            label = name
        elif identifier:
            label = f"Wertpapiername nicht erkannt — {identifier_type} {identifier}"
        else:
            label = "Wertpapier nicht erkannt"
        key = (label, movement.instrument_id is None)
        if key in seen:
            continue
        seen.add(key)
        issue = next((value for value, code in _missing_pairs(item) if code == "INSTRUMENT_UNRESOLVED"), None)
        summaries.append({
            "label": label,
            "mapping": "Zuordnung offen" if movement.instrument_id is None else "Zugeordnet",
            "issue": f"Prüfen: {issue}" if issue and movement.instrument_id is None else None,
            "create": _create_params(item, name, parsed_isin, parsed_wkn) if movement.instrument_id is None else None,
        })
    if not summaries and (parsed_isin or parsed_wkn or references.get("security_name")):
        # V10-100: Instrumentauflösung liefert die Vorschau (instrument_ids); die Oberfläche löst nicht selbst auf.
        instrument_id = item.instrument_ids[0] if len(item.instrument_ids) == 1 else None
        issue = None
        if not instrument_id:
            issue = next((value for value, code in _missing_pairs(item) if code == "INSTRUMENT_UNRESOLVED"),
                         "mehrere Instrumente passen" if len(item.instrument_ids) > 1 else None)
        master = None
        if instrument_id:
            try:
                master = _request_memo("instrument", instrument_id, lambda: workflow.get_instrument(instrument_id))
            except ApplicationError:
                master = None
        name = references.get("security_name") or (master.name if master else None)
        identifier = parsed_isin or parsed_wkn or (master.isin or master.wkn if master else None)
        identifier_type = "ISIN" if parsed_isin or (master and master.isin and not parsed_wkn) else "WKN"
        label = f"{name} — {identifier_type} {identifier}" if name and identifier else name or f"Wertpapiername nicht erkannt — {identifier_type} {identifier}" if identifier else "Wertpapier nicht erkannt"
        summaries.append({
            "label": label,
            "mapping": "Zugeordnet" if instrument_id else "Zuordnung offen",
            "issue": f"Prüfen: {issue}" if issue else None,
            "create": _create_params(item, name, parsed_isin, parsed_wkn) if not instrument_id else None,
        })
    return tuple(summaries)


def _create_params(item, name, isin, wkn):
    """Vorbelegung für „Instrument anlegen“; nicht, wenn die Übernahme das Instrument selbst anlegt."""
    if getattr(item, "instrument_resolution", None) == "will_create" or not (isin or wkn):
        return None
    return {key: value for key, value in (("name", name), ("isin", isin), ("wkn", wkn)) if value}


# Übertragsvorschläge: Wirksamkeitstage höchstens 3 Tage auseinander (Nutzerentscheidung 10. November 2026).
TRANSFER_MAX_DAY_DIFFERENCE = 3
TRANSFER_SUGGESTION_LIMIT = 200
TRANSFER_BULK_SUGGESTION_LIMIT = 10_000
ASSIGNMENT_LIMIT = 200


REVERSAL_REFERENCE_LABELS = (
    ("reversal_original_reference", "Referenz der ursprünglichen Abrechnung"),
    ("reversal_original_ex_date", "Ursprünglicher Ex-Tag"),
    ("reversal_original_payment_date", "Ursprünglicher Zahltag"),
    ("reversal_original_business_date", "Ursprünglicher Geschäftstag"),
    ("reversal_original_value_date", "Ursprüngliche Valuta"),
    ("reversal_original_booking_date", "Ursprünglicher Buchungstag"),
    ("reversal_quantity", "Ursprüngliche Stückzahl"),
    ("reversal_of_source_event_id", "Parser-Event des Ursprungs"),
)


def _reversal_targets(workflow: ImportWorkflow, preview, item) -> dict | None:
    """V10-75: bestätigbare Paare (Originalgutschrift + tatsächliche Belastung) ausschließlich aus dem Kern."""
    if item.kind != "REVERSAL":
        return None
    try:
        targets = workflow.list_dividend_reversal_targets(preview.import_id, item.candidate_id)
    except ApplicationError as error:
        return {"pairs": (), "message": error.message}
    pairs = []
    for target in targets:
        try:
            instrument = workflow.get_instrument(target.instrument_id).name
        except ApplicationError:
            instrument = f"Instrument {target.instrument_id[:8]}"
        pairs.append({
            "value": f"{target.original_event_id}|{target.cash_event_id}",
            "instrument": instrument,
            "original": {"date": target.original_booking_date.isoformat(), "amount": f"{target.original_amount.text} {target.original_currency}",
                         "account": _account_label(workflow, target.original_account_id),
                         "url": url_for("transaction_detail", event_id=target.original_event_id)},
            "cash": {"date": target.cash_booking_date.isoformat(), "amount": f"{target.cash_amount.text} {target.cash_currency}",
                     "account": _account_label(workflow, target.cash_account_id),
                     "url": url_for("transaction_detail", event_id=target.cash_event_id)},
            "reason": target.match_reason,
        })
    pending_original = None if pairs else workflow.pending_reversal_original(preview, item)
    message = (None if pairs else
               PENDING_REVERSAL_ORIGINAL_MESSAGE.format(document=pending_original) + "." if pending_original else
               "Keine bestätigbare Originalgutschrift mit tatsächlicher Kontobelastung gefunden – "
               "Zuordnung gesperrt. Fehlende Belege zuerst importieren oder den Storno ignorieren.")
    return {"pairs": tuple(pairs), "message": message}


def _reversal_summary(item) -> dict | None:
    """Belegter Stornobezug aus den Vorschau-Referenzen; nur Anzeige, V10 verknüpft noch nicht automatisch."""
    references = dict(item.references)
    facts = tuple((label, references[key]) for key, label in REVERSAL_REFERENCE_LABELS if references.get(key))
    if not facts:
        return None
    original = references.get("reversal_original_reference")
    return {"facts": facts, "search_url": url_for("transactions_page", q=original) if original else None}


def _instrument_identity(instrument) -> dict:
    """ISIN, WKN und Ticker aus dem Instrumentstammsatz; nur gespeicherte Kennungen, nichts ergänzt."""
    if instrument is None:
        return {"isin": None, "wkn": None, "ticker": None}
    tickers = sorted((value.value, value.context) for value in instrument.identifiers
                     if value.identifier_type.casefold() == "ticker")
    ticker = None
    if tickers:
        value, context = tickers[0]
        ticker = value if context.casefold() in ("", "standard") else f"{value} ({context})"
    return {"isin": instrument.isin, "wkn": instrument.wkn, "ticker": ticker}


ENTRY_PRICE_DISPLAY_SCALE = 4


def _rational_money_view(value, currency) -> dict | None:
    """Exakter Kernwert (rational); nicht abbrechende Brüche nur zur Anzeige gerundet und mit „≈“ gekennzeichnet."""
    if value is None:
        return None
    exact = _quantity_text(value)
    if "/" in exact:
        return {"text": "≈ " + value.display(ENTRY_PRICE_DISPLAY_SCALE), "currency": currency or "", "tone": "", "title": f"exakt {exact}"}
    return {"text": exact, "currency": currency or "", "tone": ""}


def _rounded_rational_view(value, currency, *, signed=False) -> dict | None:
    """Kernwert (rational) für die Anzeige auf ENTRY_PRICE_DISPLAY_SCALE Stellen; gerundete Werte mit „≈“ und exaktem
    Wert im Tooltip (z. B. Kaufkurs aus Belegen = Kosten ÷ Stück)."""
    if value is None:
        return None
    exact = _quantity_text(value)
    rounded = value.display(ENTRY_PRICE_DISPLAY_SCALE)
    tone = amount_tone(rounded if value.numerator else "0") if signed else ""
    if value.is_exact_at_scale(ENTRY_PRICE_DISPLAY_SCALE):
        return {"text": exact, "currency": currency or "", "tone": tone}
    return {"text": "≈ " + rounded, "currency": currency or "", "tone": tone, "title": f"exakt {exact}"}


def _money_view(value, currency, *, signed=False) -> dict | None:
    """Belegter Betrag laut Report als exakter Dezimaltext; fehlend bleibt None (Anzeige „unbekannt“), nie 0."""
    if value is None:
        return None
    return {"text": value.text, "currency": currency or "", "tone": amount_tone(value.text) if signed else ""}


def _cent_money_view(value, currency, *, signed=False) -> dict | None:
    """Wie ``_money_view``; Werte mit mehr als zwei Nachkommastellen (berechnete Kurswerte, Stück × Kurs) nur zur
    Anzeige auf Cent gerundet, mit „≈“ und exaktem Wert im Tooltip."""
    view = _money_view(value, currency, signed=signed)
    if view and not RationalAmount.from_decimal(value.text).is_exact_at_scale(2):
        view = {**view, "text": "≈ " + RationalAmount.from_decimal(value.text).display(2), "title": f"exakt {value.text}"}
    return view


def _cent_view(view: dict | None) -> dict | None:
    """Fertige Betragsansicht nur zur Anzeige auf Cent runden („≈“, exakter Wert im Tooltip). Nutzerauftrag 19.12.2026:
    FIFO-Kaufwerte nach Abspaltungen (Daimler Truck, Mercedes-Benz) tragen den exakten Kostenanteil mit vielen Stellen."""
    if not view or "/" in view["text"]:
        return view
    exact = view["text"].removeprefix("≈ ")
    value = RationalAmount.from_decimal(exact)
    if value.is_exact_at_scale(2):
        return view
    return {**view, "text": "≈ " + value.display(2), "title": view.get("title") or f"exakt {exact}"}


def _cent_rational_view(value, currency, *, signed=False) -> dict | None:
    """Berechneter Kernwert (rational) auf Cent gerundet; „≈“ und exakter Wert im Tooltip, wenn nicht centgenau."""
    if value is None:
        return None
    rounded = value.display(2)
    view = _money_view(ExactValue(rounded), currency, signed=signed)
    if view and not value.is_exact_at_scale(2):
        view = {**view, "text": "≈ " + view["text"], "title": f"exakt {_quantity_text(value)}"}
    return view


def _api_price_view(item) -> dict:
    """Kurs-API-Bewertung einer Position (Kern ``api_*``, Nutzerentscheidung 8. Dezember 2026); nur Anzeige."""
    if getattr(item, "api_price", None) is None:
        return {"api_price": None, "api_market_value": None}
    currency = item.api_value_currency
    source = (item.api_price_source or "").removeprefix("kurs-api:")
    timestamp = getattr(item, "api_price_timestamp", None)
    online_time = datetime.fromisoformat(timestamp).astimezone().strftime("%H:%M:%S") if timestamp else None
    return {
        "api_price": _rational_money_view(item.api_price, item.api_price_currency),
        "api_price_date": item.api_price_date.isoformat() if item.api_price_date else None,
        "api_source": ("Yahoo Finance · Onlinekurs" if source == "yahoo-live" else f"Kurs-API ({source})" if source else "Kurs-API"),
        "api_online_time": online_time,
        "api_fx_rate": _quantity_text(item.api_fx_rate) if item.api_fx_rate is not None else None,
        "api_market_value": _cent_rational_view(item.api_market_value, currency),
        "api_purchase_value": _cent_rational_view(item.api_purchase_value, currency),
        "api_purchase_source": item.api_purchase_source,
        "api_gain_loss": _cent_rational_view(item.api_gain_loss, currency, signed=True),
        "api_return_ratio": item.api_return_ratio,
    }


def _valuation_view(item) -> dict | None:
    """Stichtagsbewertung aus dem Kern; historische Reportbeträge bleiben für den Belegvergleich erhalten."""
    value = getattr(item, "valuation", None)
    if value is None:
        return None
    return {"market_value": _cent_rational_view(value.market_value, value.currency),
            "price": _rational_money_view(value.price, value.price_currency),
            "price_date": value.price_date.isoformat() if value.price_date else None,
            "source": value.source, "gain_loss": _cent_rational_view(value.gain_loss, value.currency, signed=True),
            "purchase_value": _cent_rational_view(value.purchase_value, value.currency),
            "purchase_source": getattr(value, "purchase_source", None),
            "uncovered": (neu_view.quantity_text(_quantity_text(value.uncovered_quantity))
                          if getattr(value, "uncovered_quantity", None) is not None else None),
            "uncovered_exact": (_quantity_text(value.uncovered_quantity)
                                if getattr(value, "uncovered_quantity", None) is not None else None),
            "purchase_report_dates": tuple(day.strftime("%d.%m.%Y") for day in getattr(value, "purchase_report_dates", ())),
            "fx_rate": (_quantity_text(value.price / value.unit_value)
                        if value.price is not None and value.unit_value is not None and value.unit_value.numerator != 0
                        and value.price_currency != value.currency else None),
            "return_ratio": value.return_ratio}


def _combined_holding_rows(rows, combined) -> tuple[dict, ...]:
    """Ersetzt die Zeilen eines Wertpapiers aus mehreren Depots durch eine Zeile mit den Kernwerten der Zusammenfassung.

    Die Zeile steht an der Stelle der ersten Teilzeile; Stammdaten (Name, Kennungen) stammen aus dieser. Nur Anzeige."""
    by_instrument = {item.instrument_id: item for item in combined if len(item.account_ids) > 1}
    result, done = [], set()
    for row in rows:
        item = by_instrument.get(row["instrument_id"])
        if item is None:
            result.append(row)
            continue
        if item.instrument_id in done:
            continue
        done.add(item.instrument_id)
        names = {other["account_id"]: other["account"] for other in rows if other["instrument_id"] == item.instrument_id}
        result.append({
            **row,
            "accounts": tuple(names.get(account_id, f"Depot {account_id[:8]}") for account_id in item.account_ids),
            "current": _quantity_text(item.current_quantity),
            "status_code": item.status, "status": DEPOT_HOLDING_STATUS_LABELS.get(item.status, item.status),
            "report_as_of": item.report_as_of.isoformat() if item.report_as_of else "verschiedene Reportstichtage",
            "market_value": _money_view(item.market_value, item.market_value_currency),
            "purchase_value": _money_view(item.purchase_value, item.purchase_value_currency),
            "fifo_cost": _rational_money_view(item.fifo_cost_basis, item.fifo_cost_currency),
            "gain_loss": _money_view(item.gain_loss, item.gain_loss_currency, signed=True),
            "entry_price": _rational_money_view(item.entry_price, item.entry_price_currency),
            "entry_price_source": item.entry_price_source, "entry_basis": None, "entry_document_url": None,
            "wkn": item.security_wkn or row["wkn"],
            # Kurs, Kursdatum, Quelldepot und Wertentwicklung wählt bzw. rechnet der Kern (CombinedDepotHolding).
            "return_ratio": item.return_ratio, "price": _money_view(item.price, item.price_currency),
            "price_date": item.price_date.isoformat() if item.price_date else None,
            "price_source": (names.get(item.price_account_id, f"Depot {item.price_account_id[:8]}")
                             if item.price_account_id else None),
            **_api_price_view(item),
            "valuation": _valuation_view(item),
        })
    return tuple(result)


def _parser_event_number(candidate_id: str) -> str | None:
    """Parser-Ereigniskennung (z. B. „event-2b3f…“) aus der Kandidaten-ID „<Dokument>:<Ereignis>“; nur Anzeige."""
    _document, _separator, event_id = candidate_id.partition(":")
    return event_id if event_id.startswith("event-") else None


def _report_position_create_params(position):
    """Vorbelegung „Instrument anlegen“ für eine Finanzreport-Depotposition ohne Stammsatz.

    Wie der Parseradapter: 12-stellige Kennung als ISIN, sonst als WKN. Nur belegte Werte, nichts ergänzt.
    """
    identifier = (position.security_id or "").strip()
    if not identifier:
        return None
    key = "isin" if len(identifier) == 12 else "wkn"
    name = (position.security_name or "").strip()
    # Parser 0.13.0: zusätzlich belegte WKN neben der ISIN ebenfalls vorschlagen.
    wkn = (getattr(position, "security_wkn", None) or "").strip() if key == "isin" else ""
    return {key: identifier, **({"wkn": wkn} if wkn else {}), **({"name": name} if name else {})}


def _shared_document_warnings(preview) -> dict[str, set]:
    """Meldungen, die an jedem Kandidaten eines Belegs gleich hängen (Dokumentmeldungen des Parsers, V10-82).

    Nur Darstellung: sie stehen einmal beim Beleg statt an jeder Karte; Inhalt und Sperrwirkung bleiben unverändert.
    """
    by_document: dict[str, list] = {}
    for item in preview.items:
        by_document.setdefault(item.document_id, []).append(item)
    shared = {}
    for document_id, items in by_document.items():
        if len(items) < 2:
            continue
        common = set(items[0].warnings)
        for item in items[1:]:
            common &= set(item.warnings)
        common = {value for value in common if value.code != "FINANZREPORT_NO_MATCH"}
        if common:
            shared[document_id] = common
    return shared


def _document_warning_views(preview) -> tuple[dict, ...]:
    shared = _shared_document_warnings(preview)
    views = []
    for document_id, values in shared.items():
        items = [item for item in preview.items if item.document_id == document_id]
        first = items[0]
        messages = sorted(({"severity": value.severity, "code": value.code, "message": value.message,
                            "count": first.warnings.count(value)} for value in values),
                          key=lambda value: (value["severity"] != "ERROR", value["code"]))
        views.append({"document_name": first.document_name or document_id, "candidates": len(items), "messages": tuple(messages)})
    return tuple(views)


EVENT_ID_PATTERN = re.compile(r"\bevent-[0-9a-f]{6,64}\b")


def _duplicate_compare_links(preview, item, warnings) -> dict[str, str]:
    """Prüfzeile → Vergleichsseite, wenn eine Dublettenmeldung genau zwei Kandidaten derselben Vorschau nennt.

    Die Ereigniskennungen stammen aus der Parsermeldung; ohne zwei eindeutig vorhandene Kandidaten kein Link (nur Anzeige).
    """
    candidates = {value.candidate_id for value in preview.items}
    links = {}
    for value in warnings:
        if value.code != "POSSIBLE_DUPLICATE":
            continue
        event_ids = tuple(dict.fromkeys(EVENT_ID_PATTERN.findall(value.message)))
        if len(event_ids) != 2:
            continue
        pair = tuple(f"{item.document_id}:{event_id}" for event_id in event_ids)
        if all(candidate in candidates for candidate in pair):
            links[f"Prüfen: {value.message}"] = url_for("compare_candidates", import_id=preview.import_id, a=pair[0], b=pair[1])
    return links


COMPARE_FIELDS = (
    ("event_number", "Event"), ("kind", "Vorgang"), ("status", "Prüfstatus"), ("decision_status", "Entscheidung"),
    ("source_name", "Quelle"), ("counterparty", "Gegenpartei"), ("purpose", "Verwendungszweck"),
)


def _compare_rows(left: dict, right: dict) -> tuple[dict, ...]:
    """Feldweise Gegenüberstellung zweier aufbereiteter Kandidaten; „differs“ nur zur Hervorhebung, keine Fachentscheidung."""
    def text(value):
        return "" if value is None else str(value)

    def lines(values):
        return "\n".join(values)

    def movements(view):
        return lines(f"{m['type']} · {m['date']} · {m['account']} · {m['amount']} {m['unit']}".strip() for m in view["movements"])

    def dates(view):
        return lines(f"{d['meaning']}: {d['value']}" for d in view["dates"])

    def references(view):
        return lines(f"{key}: {value}" for key, value in view["references"])

    def components(view):
        return lines(f"{c['category']}/{c['kind']}: {c['amount']} {c['currency']}".strip() for c in view["components"])

    rows = [(label, text(left.get(key)), text(right.get(key))) for key, label in COMPARE_FIELDS]
    rows += [
        ("Bewegungen", movements(left), movements(right)),
        ("Datumsangaben", dates(left), dates(right)),
        ("Referenzen", references(left), references(right)),
        ("Gebühren/Steuern/Details", components(left), components(right)),
        ("Originaltext", text(left.get("original_text")), text(right.get("original_text"))),
    ]
    return tuple({"label": label, "left": a or "–", "right": b or "–", "differs": a != b} for label, a, b in rows)


def _report_section_views(preview, accounts) -> tuple[dict, ...]:
    """Offene Kontoabschnitte historischer Finanzreports je Beleg, einmal statt an jeder Buchung (nur Anzeige).

    Vorschläge kommen aus der Vorschau (Anwendungslogik); hier werden sie nur benannt und zuerst gelistet.
    """
    by_key: dict[tuple, dict] = {}
    for item in preview.items:
        for movement in item.movements:
            if (movement.movement_type != "cash" or movement.account_id or not movement.report_section
                    or not movement.account_context or movement.account_assignment != "unresolved"):
                continue
            key = (item.document_id, movement.account_context, movement.report_section)
            view = by_key.setdefault(key, {
                "document_name": item.document_name or item.document_id, "candidate_id": item.candidate_id,
                "number": movement.report_section.partition("/")[0], "section": movement.report_section.partition("/")[2],
                "suggestions": dict.fromkeys(movement.account_suggestions), "bookings": set()})
            view["bookings"].add(item.candidate_id)
    if not by_key:
        return ()
    cash = sorted((value for value in accounts if value.kind == "cash"), key=lambda value: value.name.casefold())
    views = []
    for view in by_key.values():
        suggested = [account for account in cash if account.account_id in view["suggestions"]]
        others = [account for account in cash if account.account_id not in view["suggestions"]]
        options = tuple({"value": f"{account.account_id}|{account.revision}",
                         "label": account.name + (f" · {account.institution}" if account.institution else "")
                                  + ("" if account.active else " · inaktiv"),
                         "ibans": ", ".join(item.value for item in account.identifiers if item.identifier_type.casefold() == "iban"),
                         "suggested": account in suggested}
                        for account in (*suggested, *others))
        views.append({"document_name": view["document_name"], "candidate_id": view["candidate_id"], "number": view["number"],
                      "section": view["section"], "bookings": len(view["bookings"]), "options": options,
                      "preselect": options[0]["value"] if len(suggested) == 1 else None,
                      "suggestions": len(suggested)})
    return tuple(views)


def _account_section_chain_views(preview, accounts) -> tuple[dict, ...]:
    """Bereitet Kern-Saldenketten für die Reportfolge auf, ohne Salden neu zu berechnen."""
    account_names = {account.account_id: account.name for account in accounts}
    document_names = {document.document_id: document.name for document in preview.documents}
    status_labels = {
        "matched": "Saldo passt",
        "mismatch": "Saldoabweichung",
        "gap": "Lücke in der Reportfolge",
        "unknown": "Kein Vergleich verfügbar",
    }
    rows = []
    for document in preview.documents:
        for section in document.account_sections:
            if not (section.opening_date or section.opening_balance or section.previous_closing_date
                    or section.previous_closing_balance or section.chain_status != "unknown"):
                continue
            if section.card_last_four:
                name = f"Kreditkarte ···· {section.card_last_four}"
            elif section.account_id and section.account_id in account_names:
                name = account_names[section.account_id]
            elif section.report_section:
                name = section.report_section.partition("/")[2] or section.report_section
            else:
                name = "Kontoabschnitt ohne Zuordnung"
            previous = "Unbekannt"
            if section.previous_closing_date or section.previous_closing_balance:
                previous = " ".join(value for value in (
                    section.previous_closing_date.isoformat() if section.previous_closing_date else None,
                    section.previous_closing_balance.text if section.previous_closing_balance else None,
                    section.currency,
                ) if value)
            opening = " ".join(value for value in (
                section.opening_date.isoformat() if section.opening_date else None,
                section.opening_balance.text if section.opening_balance else None,
                section.currency,
            ) if value) or "Unbekannt"
            rows.append({
                "document_name": document_names.get(document.document_id, document.document_id),
                "account_name": name,
                "previous_closing": previous,
                "opening": opening,
                "status": status_labels.get(section.chain_status, section.chain_status),
                "message": section.chain_message or "",
                "chain_status": section.chain_status,
            })
    return tuple(rows)


SHARED_WARNING_BLOCKER = ("Belegmeldungen (oben unter „Meldungen zum Beleg“) verhindern die automatische Neuanlage. "
                          "Bereits gebucht? Bestehender Buchung zuordnen. Sonst „Ignorieren“ und den Beleg nach Klärung erneut importieren.")
IN_DOCUMENT_DUPLICATE_BLOCKER = ("Gleiche Zeile mehrfach in diesem Beleg, keine vorhandene Buchung gefunden. Jede Zeile einzeln "
                                 "prüfen: echte eigene Buchung → „Annehmen (Beleg buchen)“, doppelt gelesen → „Ignorieren“.")
OWN_BOOKING_BLOCKER = ("Eine Buchung mit gleichem Betrag ist an einem anderen Tag oder aus einer anderen Quelle vorhanden. Dieselbe Zahlung → "
                       "„Zuordnen“ oder „Ignorieren“, eine weitere Zahlung → „Eigene Buchung anlegen“.")


def _balance_only(item) -> bool:
    """Informationskandidat, den der Parseradapter nur für die Saldenprüfung eines Kontos ohne Buchungen anlegt."""
    return item.review_status == "information" and not item.movements and ":balance:" in item.candidate_id


def _present_preview(workflow: ImportWorkflow, preview):
    presented = []
    shared_warnings = _shared_document_warnings(preview)
    decisions = {value.candidate_id: value.decision.decision for value in preview.decisions}
    decided_targets = {value.candidate_id: value.decision.target_id for value in preview.decisions if value.decision.decision == "link"}
    review = _review_items(workflow, preview)
    auto = _auto_actions(workflow, preview, review)
    decision_labels = {"accept": "Kandidat angenommen", "link": "Als Ergänzungsbeleg zugeordnet", "ignore": "Kandidat ignoriert",
                       "accept_unmatched": "Als neue Buchung ohne Bankreferenz vorgemerkt"}
    for item in preview.items:
        if _balance_only(item):
            continue  # reiner Träger der Saldenprüfung; die Saldenprüfung wird beim Import nicht angezeigt
        movements = []
        for movement in item.movements:
            movement_checks = ()
            if movement.account_id is None:
                kind = "Depot" if movement.movement_type == "quantity" else "Geldkonto"
                movement_checks = (f"Prüfen: {kind} nicht zugeordnet",)
                if movement.movement_type == "cash" and movement.report_section and movement.account_context:
                    movement_checks = (f"Prüfen: {kind} nicht zugeordnet – Abschnitt „{movement.report_section.partition('/')[2]}“ "
                                       "oben unter „Kontoabschnitte ohne Kontozuordnung“ zuordnen",)
            movements.append({
                "type": "Geldbewegung" if movement.movement_type == "cash" else "Mengenbewegung",
                "date": movement.date.isoformat() if movement.date else "Unbekannt",
                "account": _account_label(workflow, movement.account_id),
                "account_reference": movement.account_reference or "",
                "amount": movement.amount.text if movement.amount else "Unbekannt",
                "unit": movement.currency or ("Stück" if movement.movement_type == "quantity" else ""),
                "assignment": ASSIGNMENT_LABELS[movement.account_assignment],
                "checks": movement_checks,
            })
        dates = tuple({
            "meaning": value.meaning.replace("_", " "),
            "value": value.value.isoformat() if value.value else "Unbekannt",
            "reason": value.unknown_reason or "",
        } for value in item.dates)
        report_as_of = getattr(getattr(item, "report_snapshot", None), "as_of", None)
        if not dates and report_as_of:
            # Depot-Snapshot: der belegte Reportstichtag ist das Datum des Kandidaten (Karte und Tabellen-Vorschau).
            dates = ({"meaning": "Reportstichtag", "value": report_as_of.isoformat(), "reason": ""},)
        components = tuple({
            "category": value.category,
            "kind": value.kind,
            "amount": value.amount.text if value.amount else "Unbekannt",
            "currency": value.currency or "",
            "effect": value.effect,
        } for value in item.components)
        evidence = tuple({
            "page": value.page_number or "Unbekannt",
            "field": value.field or "Feld unbekannt",
            "excerpt": value.excerpt or "Kein Textauszug vorhanden",
        } for value in item.source_evidence)
        warnings = tuple({
            "severity": value.severity,
            "code": value.code,
            "message": value.message,
        } for value in item.warnings)
        finanzreport = _is_finanzreport_row(item)
        unmatched_blocker = _unmatched_blocker(item) if finanzreport else None
        document_shared = shared_warnings.get(item.document_id, set())
        own_warnings = [value for value in item.warnings if value not in document_shared]
        if (unmatched_blocker and document_shared and not item.conflicts and item.movements and all(m.account_id for m in item.movements)
                and _missing_codes_of(item) <= {"BANK_REFERENCE_MISSING"}
                and all(value.code == "FINANZREPORT_NO_MATCH" for value in own_warnings)):
            unmatched_blocker = SHARED_WARNING_BLOCKER
        auto_action = auto.get(item.candidate_id)
        baader = _is_baader_trade(item)
        waived = finanzreport and (decisions.get(item.candidate_id) in FINANZREPORT_DECISIONS or auto_action is not None)
        baader_linked = baader and decisions.get(item.candidate_id) == "link" and _baader_linkable(item)
        # Reportzeilen haben nie eine Bankreferenz; das erklärt der Hinweis „Referenzlose Reportzeile“ an der Karte.
        checks = list(f"Prüfen: {value}" for value, code in _missing_pairs(item)
                      if not ((waived or finanzreport) and code == "BANK_REFERENCE_MISSING")
                      and not (baader_linked and code == "CASH_EXPECTED_ONLY"))
        linked = _link_resolves_conflicts(item, decisions.get(item.candidate_id))
        if not linked and auto_action not in ("link", "ignore"):
            # Nach „Als Ergänzungsbeleg zuordnen“ ist der Dublettenhinweis geklärt; die Entscheidung steht darüber.
            checks.extend(f"Prüfen: {value.message}" for value in item.conflicts)
        # Der Kein-Treffer-Hinweis begründet die automatische Neuanlage; er steht dort statt als Prüfpunkt.
        # Belegweite Meldungen stehen einmal beim Beleg; Kein-Treffer ist bei Reportzeilen Begründung, kein eigener Prüfpunkt.
        core_state = review.get(item.candidate_id)
        # Gleiche Zeile mehrfach im selben Beleg, ohne vorhandene Buchung: der Kern erlaubt die einzelne Annahme.
        in_document_accept = bool(item.conflicts and core_state is not None
                                  and "accept_unmatched" in core_state.allowed_actions)
        if in_document_accept and finanzreport:
            unmatched_blocker = OWN_BOOKING_BLOCKER if _own_booking(item) else IN_DOCUMENT_DUPLICATE_BLOCKER
        # V10-99: Ist der Kandidat laut Kern erledigt, sind Warnungen nur noch Hinweise (z. B. „Kein Treffer“ als
        # Begründung der Neuanlage), keine roten Prüfpunkte.
        core_resolved = core_state is not None and core_state.resolved and decisions.get(item.candidate_id) != "ignore"
        relevant = [value for value in own_warnings if value.severity in {"WARNING", "ERROR"}
                    and not ((auto_action == "create" or finanzreport) and value.code == "FINANZREPORT_NO_MATCH")]
        # Ein offen abgelegter Zweitbeleg (V10-117) behält Dublettenhinweise als Prüfpunkt mit Vergleichsfenster.
        notices = [value.message for value in relevant if core_resolved and value.severity == "WARNING"
                   and not (auto_action == "park" and value.code == "POSSIBLE_DUPLICATE")]
        checks.extend(f"Prüfen: {value.message}" for value in relevant if value.message not in notices)
        if auto_action == "ignore":
            notices = list(dict.fromkeys((*(value.message for value in item.conflicts), *notices)))
        if _core_blocked(core_state, item.candidate_id in decisions) and core_state.blocker_message and decisions.get(item.candidate_id) != "ignore" \
                and not any(core_state.blocker_message in value for value in checks):
            # V10-99: Sperrgrund, den nur der Kern kennt (z. B. gleiche Bankreferenz in mehreren Belegen dieses Imports).
            checks.append(f"Prüfen: {core_state.blocker_message}")
        check_links = _duplicate_compare_links(preview, item, own_warnings)
        decision_missing = item.review_status not in NO_DECISION_STATUSES and item.candidate_id not in decisions and auto_action is None
        ignored = decisions.get(item.candidate_id) == "ignore"
        if ignored:
            # Ignorierte Kandidaten bucht commit_import nicht; ihre Prüfpunkte blockieren die Übernahme nicht mehr.
            checks = []
        blocker_in_checks = False
        if decision_missing and finanzreport:
            if unmatched_blocker is None or item.conflicts:
                checks.insert(0, "Prüfen: Entscheidung fehlt – referenzlose Reportzeile: als neue Buchung übernehmen, zuordnen oder ignorieren")
            else:
                # Eine Zeile statt Entscheidungshinweis plus gesondertem Sperrgrund.
                checks.insert(0, f"Prüfen: Entscheidung fehlt – {unmatched_blocker}")
                blocker_in_checks = True
        elif decision_missing and in_document_accept:
            checks.insert(0, "Prüfen: Entscheidung fehlt – „Eigene Buchung anlegen“, zuordnen oder „Ignorieren“ wählen")
        elif decision_missing and baader:
            checks.insert(0, "Prüfen: Entscheidung fehlt – Baader-Abrechnung nur als Zweitbeleg einer vorhandenen Kauf-/Verkaufsbuchung zuordnen oder ignorieren"
                          if _baader_linkable(item) else
                          "Prüfen: Entscheidung fehlt – keine passende vorhandene Kauf-/Verkaufsbuchung; Baader-Abrechnung bucht nicht selbst, „Ignorieren“ wählen")
        elif decision_missing and item.review_status in IGNORE_ONLY_STATUSES:
            state = review.get(item.candidate_id)
            if state is not None and "accept" in state.allowed_actions:
                checks.insert(0, "Prüfen: Entscheidung fehlt – Depotbestand laut Report annehmen oder ignorieren"
                              if _is_report_snapshot(item) else
                              "Prüfen: Entscheidung fehlt – „Kandidat prüfen / annehmen“ oder „Ignorieren“ wählen")
            else:
                reason = (state.blocker_message if state is not None and state.blocker_code != "HANDLER_NOT_RELEASED"
                          and state.blocker_message else "Vorgangstyp nicht freigegeben")
                checks.insert(0, f"Prüfen: Entscheidung fehlt – {reason}; „Ignorieren“ wählen, um die übrigen Kandidaten zu übernehmen")
        elif decision_missing:
            checks.insert(0, "Prüfen: Entscheidung fehlt – „Kandidat prüfen / annehmen“ oder „Ignorieren“ wählen")
        link_targets = _link_targets(workflow, item)
        if decision_missing and len(link_targets) > 1:
            checks.append(f"Prüfen: {len(link_targets)} mögliche Zielbuchungen – beim Zuordnen genau eine auswählen")
        auto_notice = None
        if auto_action == "create":
            auto_notice = ("Kein Treffer: Diese Zeile wird beim Übernehmen automatisch als neue Buchung angelegt. "
                           "Ist sie bereits gebucht, „Ignorieren“ oder einer Buchung zuordnen.")
        elif auto_action == "link" and any(value.message.startswith("Diese Belegzeile ist bereits") for value in item.conflicts):
            target = link_targets[0]["label"] if link_targets else "vorhandene Buchung"
            auto_notice = (f"Bereits übernommen: Diese Zeile derselben Datei ist schon {target} zugeordnet. "
                           "Beim Übernehmen wird nichts doppelt gebucht.")
        elif auto_action == "link" and any(value.message == INCOME_TEXT_MATCH_MESSAGE for value in item.conflicts):
            target = link_targets[0]["label"] if link_targets else "vorhandene Buchung"
            auto_notice = (f"Buchungstext-Treffer: Betrag und Wertpapier dieser Gutschrift stehen im Originalbuchungstext von {target} "
                           "(Steuerabzug höchstens 26,375 %). Beim Übernehmen wird der Beleg automatisch als Zweitbeleg zugeordnet; "
                           "der gebuchte Betrag bleibt, keine neue Buchung.")
        elif auto_action == "link":
            target = link_targets[0]["label"] if link_targets else "vorhandene Buchung"
            auto_notice = (f"Einziger exakter Treffer: Diese Zeile wird beim Übernehmen automatisch als Zweitbeleg zugeordnet zu {target}. "
                           "Der Kern prüft die Zuordnung dabei erneut; keine neue Buchung.")
        elif auto_action == "ignore":
            auto_notice = ("Eine gleiche oder mehrdeutige Buchung ist bereits vorhanden: Diese Zeile wird beim Übernehmen automatisch ignoriert "
                           "und nicht gebucht."
                           + (" Soll sie als Beleg an der vorhandenen Buchung stehen, vorher zuordnen."
                              if core_state is not None and "link" in core_state.allowed_actions else ""))
        elif auto_action == "accept":
            auto_notice = ("Ohne Warnung: Dieser Kandidat wird beim Übernehmen automatisch angenommen"
                           + (" (Depotbestand laut Report)." if _is_report_snapshot(item) else ".")
                           + " „Ignorieren“ verhindert die Übernahme.")
        elif auto_action == "park":
            auto_notice = ("Kein sicherer Treffer: Dieser Beleg wird beim Übernehmen nicht gebucht, sondern als offener Beleg abgelegt "
                           "und unter „Belege“ einer Finanzreport-Buchung zugeordnet (V10-117). "
                           "„Kandidat prüfen / annehmen“ bucht ihn ausnahmsweise direkt.")
        snapshot = getattr(item, "report_snapshot", None)
        report_snapshot = None
        if snapshot is not None:
            snapshot_positions = []
            for position in snapshot.positions:
                instrument_name = position.security_name or "Wertpapier nicht erkannt"
                if position.instrument_id:
                    try:
                        instrument_name = workflow.get_instrument(position.instrument_id).name
                    except ApplicationError:
                        pass
                snapshot_positions.append({
                    "name": instrument_name,
                    "identifier": position.security_id or "",
                    "quantity": _quantity_text(position.quantity),
                    "mapped": bool(position.instrument_id),
                    "create": _report_position_create_params(position) if not position.instrument_id else None,
                    "evidence": ", ".join(position.evidence_ids),
                })
            report_snapshot = {
                "as_of": snapshot.as_of.isoformat() if snapshot.as_of else "Unbekannt",
                "account": _account_label(workflow, snapshot.depot_account_id),
                "account_mapped": bool(snapshot.depot_account_id),
                "complete": snapshot.complete,
                "positions": tuple(snapshot_positions),
                "document_url": url_for("open_document", document_id=item.document_id) if item.document_id else None,
            }
        decision_status = decision_labels.get(decisions.get(item.candidate_id))
        if item.candidate_id in decided_targets:
            target = next((value["label"] for value in link_targets if value["event_id"] == decided_targets[item.candidate_id]), None)
            if target:
                decision_status = f"{decision_status}: {target}"
        presented.append({
            "kind": item.suggested_kind or item.kind,
            "status": item.review_status,
            "decision_missing": decision_missing,
            "decision_status": decision_status,
            "counterparty": getattr(item, "counterparty", None),
            "purpose": getattr(item, "purpose", None),
            "auto_action": auto_action,
            "auto_notice": auto_notice,
            "baader": baader,
            "baader_linkable": _baader_linkable(item),
            "link_targets": link_targets,
            "candidate_id": item.candidate_id,
            "event_number": _parser_event_number(item.candidate_id),
            "check_links": check_links,
            "document_id": item.document_id,
            "source_name": (item.document_name or "").strip() or None,
            "source_url": url_for("open_document", document_id=item.document_id) if item.document_id else None,
            "reversal": _reversal_summary(item),
            "reversal_targets": _reversal_targets(workflow, preview, item),
            "candidate_revision": item.revision,
            "decision": decisions.get(item.candidate_id),
            # V10-99: Annehmen nur anbieten, wenn der Kern es für diesen Kandidaten erlaubt.
            "core_accept": bool(review.get(item.candidate_id) and "accept" in review[item.candidate_id].allowed_actions),
            # V10-138: Zweitbeleg mit Hinweis – Zuordnen nur anbieten, wenn der Kern es für ein Ziel erlaubt.
            "core_link": bool(review.get(item.candidate_id) and "link" in review[item.candidate_id].allowed_actions and link_targets),
            "is_snapshot": _is_report_snapshot(item),
            "finanzreport": finanzreport,
            "unmatched_blocker": unmatched_blocker,
            "in_document_accept": in_document_accept,
            "own_booking": in_document_accept and _own_booking(item),
            "blocker_in_checks": blocker_in_checks,
            "related_event": next((value.related_event_id for value in item.conflicts if value.related_event_id), None),
            "instruments": _instrument_summaries(workflow, item),
            "movements": tuple(movements),
            "account_references": tuple(
                ("Geldbewegung" if movement.movement_type == "cash" else "Mengenbewegung", movement.account_reference)
                for movement in item.movements if movement.account_reference
            ),
            "dates": dates,
            "components": components,
            "references": tuple((key, value or "Unbekannt") for key, value in item.references),
            "evidence": evidence,
            "warnings": warnings,
            "report_snapshot": report_snapshot,
            "depot_assignment": _depot_assignment(item),
            "missing": item.missing_fields,
            "checks": tuple(dict.fromkeys(checks)),
            "notices": tuple(dict.fromkeys(notices)),
            "original_text": item.original_text or "",
        })
    return tuple(presented)


LINK_RESOLVABLE_CONFLICTS = frozenset({ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT})


def _link_resolves_conflicts(item, decision: str | None) -> bool:
    """Wie commit_import: „Als Ergänzungsbeleg zuordnen“ klärt Dubletten- und Quellenhinweise, keine anderen Konflikte."""
    return decision == "link" and bool(item.conflicts) and all(value.code in LINK_RESOLVABLE_CONFLICTS for value in item.conflicts)


FINANZREPORT_DECISIONS = frozenset({"accept_unmatched", "link"})


def _is_finanzreport_row(item) -> bool:
    return item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS and item.review_status == "needs_review"


def _is_bank_reference_point(text: str) -> bool:
    return text.startswith("Bankreferenz fehlt")



def _missing_pairs(item) -> tuple[tuple[str, str], ...]:
    """V10-99: Prüfgrund mit stabilem Kerncode (PreviewItem.missing_codes); ältere Vorschauen ohne Codes werden nur für die
    bekannten Fälle über den Text eingeordnet, alles andere bleibt UNKNOWN."""
    fields = tuple(item.missing_fields)
    codes = tuple(getattr(item, "missing_codes", ()) or ())
    if len(codes) == len(fields) and codes:
        return tuple(zip(fields, codes))
    return tuple((text, "BANK_REFERENCE_MISSING" if _is_bank_reference_point(text)
                  else "CASH_EXPECTED_ONLY" if text == EXPECTED_ONLY_MISSING else "UNKNOWN") for text in fields)


def _missing_codes_of(item) -> set[str]:
    return {code for _text, code in _missing_pairs(item)}


BANK_REFERENCE_MISSING = "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden"
EXPECTED_ONLY_MISSING = "Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht"
BAADER_TRADES = frozenset({("baader.pdf", "wertpapierabrechnung", "BUY"), ("baader.pdf", "wertpapierabrechnung", "SELL"),
                           ("baader.pdf", "kryptoabrechnung", "BUY")})  # 4.70


def _no_match_warning(item) -> bool:
    return len(item.warnings) == 1 and item.warnings[0].code == "FINANZREPORT_NO_MATCH"


AUTO_ACTION_TABLE_LABELS = {"create": "automatisch: neue Buchung", "link": "automatisch: Zweitbeleg"}


def _review_items(workflow: ImportWorkflow, preview) -> dict:
    """V10-99: Kern-Reviewzustand je Kandidat (erlaubte Aktionen, automatische Aktion, Sperrgrund).

    Gehört der Zustand zu einer anderen Vorschaurevision oder ist er nicht lesbar, liefert die Funktion nichts; die
    Oberfläche bietet dann nur die vorsichtigen Standardaktionen an, verbindlich bleibt der Commit.

    Performance 14. November 2026: Innerhalb einer Anfrage wird der Zustand je Import, Vorschau- und Datenrevision
    nur einmal berechnet (die Prüfseite fragte ihn sonst mehrfach ab).
    """
    cache = g.setdefault("review_items_cache", {})
    key = (preview.import_id, preview.revision, getattr(preview, "data_revision", None))
    if key not in cache:
        cache[key] = _load_review_items(workflow, preview)
    return cache[key]


def _load_review_items(workflow: ImportWorkflow, preview) -> dict:
    try:
        review = workflow.get_import_review_state(preview.import_id)
    except ApplicationError:
        return {}
    except Exception:  # Kernfehler darf die Vorschauseite nicht abbrechen; Commit prüft weiter verbindlich.
        current_app.logger.exception("get_import_review_state fehlgeschlagen; keine Kernaktionen angezeigt")
        return {}
    if review.preview_revision != preview.revision:
        return {}
    return {state.candidate_id: state for state in review.items}


def _auto_actions(workflow: ImportWorkflow, preview, review: dict | None = None) -> dict[str, str]:
    """V10-99: automatische Commit-Aktion je unentschiedenem Kandidaten aus get_import_review_state (Kernprädikate)."""
    review = _review_items(workflow, preview) if review is None else review
    return {state.candidate_id: state.automatic_action for state in review.values()
            if state.automatic_action and state.decision is None}


def _is_report_snapshot(item) -> bool:
    return getattr(item, "report_snapshot", None) is not None


def _bulk_snapshots(preview, review: dict) -> tuple:
    """Depotbestände laut Report, die der Kern ohne weitere Klärung annehmen lässt (ausdrückliche Sammelannahme)."""
    decided = {value.candidate_id for value in preview.decisions}
    return tuple(item for item in preview.items if item.candidate_id not in decided and _is_report_snapshot(item)
                 and item.candidate_id in review and "accept" in review[item.candidate_id].allowed_actions
                 and not item.missing_fields and not item.conflicts)


def _is_baader_trade(item) -> bool:
    return (item.plugin_id, item.handler_id, item.kind) in BAADER_TRADES


def _baader_linkable(item) -> bool:
    """V10-31: Baader-Abrechnung nur als Zweitbeleg zu einer vorhandenen Kauf-/Verkaufsbuchung zuordenbar."""
    return (_is_baader_trade(item) and item.review_status == "needs_review" and not item.warnings
            and _missing_codes_of(item) == {"CASH_EXPECTED_ONLY"}
            and any(value.code == ErrorCode.POSSIBLE_DUPLICATE and value.related_event_id for value in item.conflicts))


def _unmatched_blocker(item) -> str | None:
    """Grund, warum „Als neue Buchung übernehmen“ hier nicht angeboten wird; None = anbieten.

    Nur sichtbare Vorbedingungen aus der Vorschau; die verbindliche Prüfung macht commit_import (Schnittstelle.md).
    """
    if item.conflicts:
        # V10-355: Eindeutig vorhandene Buchungen ignoriert der Kern automatisch; hier bleiben nur die unklaren Fälle.
        return ("Mögliche Dublette – nicht neu buchen, sondern prüfen und zuordnen oder ignorieren. Automatisch ignoriert V10 nur bei "
                "gleichem Betrag am selben Buchungstag und höchstens so vielen gleichen Zeilen im Beleg, wie Buchungen vorhanden sind.")
    if len(item.movements) != 1 or item.movements[0].movement_type != "cash":
        return "Die Zeile enthält nicht genau eine Geldbewegung."
    if not item.movements[0].account_id:
        return ("Geldkonto nicht zugeordnet – Konto mit passender Kennung unter „Konten & Depots“ anlegen bzw. ergänzen "
                "und die Vorschau neu erstellen, oder die Zeile ignorieren.")
    if _missing_codes_of(item) - {"BANK_REFERENCE_MISSING"} or (item.warnings and not _no_match_warning(item)):
        return "Außer der fehlenden Bankreferenz sind weitere Angaben offen."
    if not _no_match_warning(item):
        return "Die Vorschau enthält keine Kein-Treffer-Prüfung – „Vorschau aktualisieren“ wählen oder die Zeile ignorieren."
    return None


def _resolved(item, decision: str | None, auto_action: str | None = None, state=None) -> bool:
    """Blockiert dieser Kandidat die Übernahme nicht mehr? Spiegelt nur die Entscheidungswirkung; commit_import prüft verbindlich.

    V10-99: Meldet der Kern-Reviewzustand den Kandidaten als erledigt (z. B. angenommener Depotbestand), gilt er als erledigt.
    """
    if state is not None and state.resolved:
        return True
    if _core_blocked(state, decision is not None):
        return False  # Kern meldet einen Sperrgrund (z. B. gleiche Bankreferenz im selben Import); Commit würde ablehnen
    if decision == "ignore":
        return True
    if decision is None and auto_action:
        return True  # commit_import entscheidet selbst (Kein Treffer bzw. einziger exakter Treffer)
    if decision == "link" and _baader_linkable(item) and _link_resolves_conflicts(item, decision):
        return True
    missing = item.missing_fields
    status_ok = item.review_status == "complete_candidate"
    if _is_finanzreport_row(item) and decision in FINANZREPORT_DECISIONS:
        # Referenzlose Reportzeile: die ausdrückliche Entscheidung ersetzt die fehlende Bankreferenz.
        missing = tuple(value for value, code in _missing_pairs(item) if code != "BANK_REFERENCE_MISSING")
        status_ok = True
    conflicts_ok = not item.conflicts or _link_resolves_conflicts(item, decision)
    return not missing and status_ok and conflicts_ok


def _bulk_unmatched(preview, auto=None):
    """Referenzlose Finanzreportzeilen, die „Alle als neue Buchung übernehmen“ erfassen darf."""
    decided = {value.candidate_id for value in preview.decisions}
    return tuple(item for item in preview.items if item.candidate_id not in decided
                 and _is_finanzreport_row(item) and _unmatched_blocker(item) is None and item.candidate_id not in (auto or {}))


def _core_blocked(state, decided: bool) -> bool:
    """V10-99: Kern sperrt den Kandidaten trotz Entscheidung, oder er ist laut Kern eine mögliche Dublette im Import.

    Bei unentschiedenen Kandidaten ist `blocker_code` sonst oft nur ein Hinweis (warum nicht automatisch); dann zählt
    weiter die eigene Vollständigkeitsprüfung samt automatischer Annahme beim Übernehmen.
    """
    if state is None or state.resolved or not state.blocker_code or state.blocker_code == "STALE_REVISION":
        return False
    if state.blocker_code == "POSSIBLE_DUPLICATE":
        return True
    if "accept" in state.allowed_actions:
        return False
    return decided


def _bulk_acceptable(preview, review=None):
    """Kandidaten, die „Alle annehmen“ erfassen darf: vollständig, konfliktfrei, noch ohne Entscheidung, ohne Kern-Sperrgrund."""
    decided = {value.candidate_id for value in preview.decisions}
    review = review or {}
    # V10-117: offen abgelegte Zweitbelege (automatische Aktion „park“) nimmt „Alle annehmen“ nicht als Buchung an.
    return tuple(item for item in preview.items if item.candidate_id not in decided and item.review_status == "complete_candidate"
                 and not item.missing_fields and not item.conflicts and not _core_blocked(review.get(item.candidate_id), False)
                 and not (review.get(item.candidate_id) is not None and review[item.candidate_id].automatic_action == "park"))


def _own_booking(item) -> bool:
    """V10-447: Der Kern hat eine mögliche vorhandene Buchung gefunden; „Eigene Buchung“ ist nur einzeln möglich."""
    return bool(dict(item.references).get("own_booking_possible"))


def _bulk_decisions(preview, review=None):
    """Alle Kandidaten, die der Kern aktuell ausdrücklich annehmen lässt; sonst offene Kandidaten ignorieren."""
    review = review or {}
    existing = {value.candidate_id: value.decision.decision for value in preview.decisions}
    decisions = []
    for item in preview.items:
        if item.review_status in NO_DECISION_STATUSES:
            continue
        state = review.get(item.candidate_id)
        if (state is None or state.automatic_action == "park"
                or _core_blocked(state, item.candidate_id in existing)):
            continue
        if any(value.code == "TRANSFER_ONE_SIDED" for value in item.warnings):
            continue  # V10-143: einseitiger Depoteingang nur einzeln und ausdrücklich annehmen
        if _own_booking(item):
            continue  # V10-447: „Eigene Buchung“ trotz möglicher vorhandener Buchung nur einzeln
        action = "accept" if "accept" in state.allowed_actions else (
            "accept_unmatched" if "accept_unmatched" in state.allowed_actions else None)
        if action and existing.get(item.candidate_id) != action:
            decisions.append((item, action))
    return tuple(decisions)


def _bulk_links(preview, review=None):
    """V10-174: Kandidaten für „Alle als Zweitbeleg zuordnen“ – nur unentschieden, vom Kern zum Zuordnen freigegeben und
    mit genau einer Zielbuchung, die kein anderer Kandidat dieser Vorschau ebenfalls trifft; sonst einzeln entscheiden."""
    review = review or {}
    decided = {value.candidate_id for value in preview.decisions}
    found = []
    for item in preview.items:
        state = review.get(item.candidate_id)
        # V10-355: Was sonst automatisch ignoriert würde, darf weiter gesammelt zugeordnet werden.
        if (item.candidate_id in decided or state is None
                or ((state.resolved or state.automatic_action) and state.automatic_action != "ignore")
                or "link" not in state.allowed_actions
                or dict(item.references).get("duplicate_needs_decision")):   # V10-447: hier fragt der Kern ausdrücklich
            continue
        targets = _link_target_ids(item)
        if len(targets) == 1:
            found.append((item, targets[0]))
    shared = Counter(target for item in preview.items for target in _link_target_ids(item))
    return tuple((item, target) for item, target in found if shared[target] == 1)


def _bulk_ignorable(preview):
    """Nichtterminale Kandidaten, deren aktuelle Entscheidung noch nicht „ignorieren“ lautet."""
    existing = {value.candidate_id: value.decision.decision for value in preview.decisions}
    return tuple(item for item in preview.items if item.review_status not in NO_DECISION_STATUSES
                 and existing.get(item.candidate_id) != "ignore")


def _bulk_summary(preview, auto=None, review=None):
    ready = len(_bulk_acceptable(preview, review))
    unmatched = len(_bulk_unmatched(preview, auto))
    ready_ids = {item.candidate_id for item in _bulk_acceptable(preview, review)}
    snapshots = sum(1 for item in _bulk_snapshots(preview, review or {}) if item.candidate_id not in ready_ids)
    return {"ready": ready, "unmatched": unmatched, "snapshots": snapshots,
            "others": max(0, _preview_summary(preview, auto, review)["undecided"] - ready - unmatched),
            "all_accept": len(_bulk_decisions(preview, review)), "all_ignore": len(_bulk_ignorable(preview)),
            "links": len(_bulk_links(preview, review))}


# Bankkontext der Depotkennung, wie ihn der Parser setzt (comdirect: bank_name fest „comdirect“). Andere Plugins
# liefern den Kontext nicht in der Vorschau; dort keine Zuordnung anbieten, statt den Kontext zu raten.
DEPOT_LINK_ROLES = {"settlement": "Verrechnungskonto", "income_credit": "Ertragsgutschrift"}
DEPOT_CONTEXT_BY_PLUGIN = {"user.comdirect-ertraege": "comdirect", "comdirect.finanzreport": "comdirect"}


def _depot_assignment(item) -> dict | None:
    """Unbekannte Depotnummer eines Kandidaten (aus Vorschau, nie aus dem Formular) samt Bankkontext."""
    number, suggestions, context = None, (), None
    snapshot = getattr(item, "report_snapshot", None)
    if snapshot is not None and not snapshot.depot_account_id and snapshot.depot_number:
        number, suggestions = snapshot.depot_number, snapshot.depot_suggestions
    if number is None:
        movement = next((movement for movement in item.movements
                         if movement.movement_type == "quantity" and not movement.account_id and movement.account_reference), None)
        if movement is not None:
            # V10-100: Bankkontext der Depotnummer liefert die Vorschau je Mengenbewegung.
            number, suggestions, context = movement.account_reference, movement.account_suggestions, movement.account_context
    if not number:
        return None
    # Der Report-Snapshot trägt noch keinen eigenen Kontext; dort nur zur Anzeige die Pluginzuordnung des Kerns spiegeln.
    context = (context or DEPOT_CONTEXT_BY_PLUGIN.get(item.plugin_id or "") or None)
    context = context.casefold() if context else None
    return {"number": number, "context": context, "suggestions": tuple(suggestions)}


def _open_candidates(preview, auto=None, review=None) -> dict[str, str]:
    """Kandidaten, die die Übernahme noch blockieren, in Vorschaureihenfolge: ID → Grund (nur Anzeige)."""
    auto = auto or {}
    decisions = {value.candidate_id: value.decision.decision for value in preview.decisions}
    ready = {item.candidate_id for item in _bulk_acceptable(preview, review)}
    result = {}
    for item in preview.items:
        if item.review_status in NO_DECISION_STATUSES or item.candidate_id in ready:
            continue  # Information/Fehler/Dateidublette: keine Entscheidung; bereite Kandidaten nimmt „Übernehmen“ an
        decision = decisions.get(item.candidate_id)
        if decision is None and item.candidate_id not in auto:
            result[item.candidate_id] = "ohne Entscheidung"
        elif not _resolved(item, decision, auto.get(item.candidate_id), (review or {}).get(item.candidate_id)):
            result[item.candidate_id] = "ungeklärt"
    return result


def _candidate_groups(preview, auto=None, review=None) -> dict[str, str]:
    """Anzeigegruppe je Kandidat: action (Eingriff nötig), auto (automatisch), done (entschieden), info (keine Buchung)."""
    auto = auto or {}
    decided = {value.candidate_id for value in preview.decisions}
    open_ids = _open_candidates(preview, auto, review)
    ready = {item.candidate_id for item in _bulk_acceptable(preview, review)}
    groups = {}
    for item in preview.items:
        if item.candidate_id in open_ids:
            groups[item.candidate_id] = "action"
        elif item.review_status in NO_DECISION_STATUSES:
            groups[item.candidate_id] = "info"
        elif item.candidate_id in decided:
            groups[item.candidate_id] = "done"
        elif item.candidate_id in ready or item.candidate_id in auto:
            groups[item.candidate_id] = "auto"
        else:
            groups[item.candidate_id] = "done"
    return groups


def _preview_summary(preview, auto=None, review=None):
    auto = auto or {}
    cash = sum(1 for item in preview.items for movement in item.movements if movement.movement_type == "cash")
    quantity = sum(1 for item in preview.items for movement in item.movements if movement.movement_type == "quantity")
    decisions = {value.candidate_id: value.decision.decision for value in preview.decisions}
    decided = set(decisions)
    # Information, Fehler und Dateidubletten buchen nichts und brauchen keine Entscheidung; sie blockieren die Übernahme nicht.
    unresolved = sum(1 for item in preview.items if item.review_status not in NO_DECISION_STATUSES
                     and not _resolved(item, decisions.get(item.candidate_id), auto.get(item.candidate_id), (review or {}).get(item.candidate_id)))
    undecided = sum(1 for item in preview.items if item.review_status not in NO_DECISION_STATUSES and item.candidate_id not in decided
                    and item.candidate_id not in auto)
    auto_accept = len(_bulk_acceptable(preview, review))
    return {"events": len(preview.items), "cash": cash, "quantity": quantity, "unresolved": unresolved, "undecided": undecided,
            "auto_accept": auto_accept, "pending": undecided}


# Bestandsabgleich (/neu/abgleich) seitenweise: Zeilen je Abruf und Statusfilter (20.12.2026).
RECONCILIATION_PAGE_SIZE = 200
RECONCILIATION_STATES = {"abweichung": "Abweichung", "offen": "Offen", "abgeglichen": "Abgeglichen"}


def create_app(
    workflow: ImportWorkflow,
    *,
    branch: str = "unbekannt",
    commit: str = "unbekannt",
    profile: str = "isoliertes Web-Testprofil",
    logo_cache: LogoCache | None = None,
    bank_logo_cache: BankLogoCache | None = None,
    background: BackgroundService | None = None,
    checklist_file: Path | None = None,
    xray_prefetch: bool = False,
    server_sync=None,      # V10-404: Übertragung zum Server (PC) bzw. Empfang (Server); nur der Tray-Start richtet sie ein
    sync_receiver=None,
) -> Flask:
    # Windows-Registry kann .js als text/plain melden; mit nosniff würde der Browser htmx dann nicht ausführen.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    app = Flask(__name__, template_folder="templates")
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
        # Werkzeug prüft diese Grenze auch gegen rohe Upload-Blöcke (bis 64 KiB je Block); 64 KiB lehnte daher PDFs > ~64 KB ab.
        MAX_FORM_MEMORY_SIZE=MAX_FORM_FIELD_BYTES,
        MAX_FORM_PARTS=MAX_BATCH_FILES + 8,
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
        SECRET_KEY=secrets.token_urlsafe(32),
        SESSION_COOKIE_DOMAIN=None,
    )

    def csp_nonce() -> str:
        # Pro Antwort eine neue Nonce: nur Skripte aus den eigenen Vorlagen laufen, eingeschleuster Text nicht.
        if "csp_nonce" not in g:
            g.csp_nonce = secrets.token_urlsafe(16)
        return g.csp_nonce

    app.jinja_env.globals["csp_nonce"] = csp_nonce
    app.jinja_env.filters["component_label"] = component_label  # deutsche Beschriftung technischer Bestandteil-Kennungen
    app.jinja_env.globals["status_tone"] = status_tone
    app.jinja_env.globals["initials"] = initials
    # Logos liegen im selben Profilverzeichnis wie Datenbank und Belege.
    logos = logo_cache or LogoCache(workflow.storage.root / "logos", enabled=logos_enabled())
    app.jinja_env.globals["logos_enabled"] = logos.enabled
    bank_logos = bank_logo_cache or BankLogoCache(workflow.storage.root / "logos" / "banken", enabled=logos.enabled)

    def bank_logo_url(institution: str | None) -> str | None:
        """V10-361: lokale Adresse des Banklogos; None ohne bekanntes Logo oder bei abgeschalteten Logos."""
        key = bank_logo_key(institution) if bank_logos.enabled else None
        return url_for("bank_logo", key=key) if key else None
    app.jinja_env.globals["bank_logo_url"] = bank_logo_url
    # Ohne ausdrückliche Übergabe kein Online-Abruf; erst main() schaltet OpenFIGI nach Umgebung ein.

    bank_codes = BankCodeDirectory(workflow.storage.root / BANK_CODE_FILE)

    def bank_suggestion(iban: str | None) -> dict:
        """V10-41: Bank/BIC zu einer deutschen IBAN – Prüfziffer lokal, Bankname wie bei vorhandenen Konten derselben BLZ,
        sonst aus der Bankleitzahlendatei auf den Kontext des Imports gebracht (z. B. „comdirect“)."""
        value = compact_iban(iban)
        result = {"iban": value, "checksum": iban_checksum_valid(value) if value else None, "bank_code": None,
                  "bank": None, "bic": None, "source": None, "file": bank_codes.available}
        bank_code = german_bank_code(value)
        if not bank_code:
            return result
        result["bank_code"] = bank_code
        entry = bank_codes.lookup(bank_code)
        if entry:
            result["bic"] = entry.bic
        existing = next((account.institution for account in all_accounts() if account.institution and any(
            item.identifier_type.casefold() == "iban" and german_bank_code(item.value) == bank_code for item in account.identifiers)), None)
        if existing:
            result["bank"], result["source"] = existing, "vorhandenes Konto derselben Bankleitzahl"
        elif entry:
            result["bank"] = import_bank_name(entry.short_name) or import_bank_name(entry.name) or entry.short_name
            result["source"] = f"Bankleitzahlendatei: {entry.name}"
        return result

    @app.post("/bank-codes/lookup")
    def bank_code_lookup():
        """Nur lesend, ohne Netzzugriff: Vorschlag für die Kontenmaske. POST mit Formularschutz, damit die IBAN
        nicht in URL oder Zugriffsprotokoll landet."""
        return bank_suggestion(request.form.get("iban", ""))

    def find_job_id(import_id: str) -> str | None:
        """Job zum Import über die Anwendungsschnittstelle; unbekannt ergibt None (V10-101)."""
        try:
            return workflow.get_job_for_import(import_id).job_id
        except ApplicationError:
            return None

    def htmx_target() -> str | None:
        """Ziel-id einer htmx-Anfrage, die nur einen Seitenbereich austauscht; Verlaufswiederherstellung lädt die ganze Seite."""
        if request.headers.get("HX-Request") != "true" or request.headers.get("HX-History-Restore-Request") == "true":
            return None
        return request.headers.get("HX-Target") or None

    @app.after_request
    def security_headers(response):
        # Ganze Seite und htmx-Teilantwort unter derselben URL dürfen sich im Browsercache nicht vertreten.
        response.vary.add("HX-Request")
        response.vary.add("HX-Target")
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/neu/onlineabruf"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.endpoint in ("instrument_logo", "bank_logo", "doc_html"):
            # Fremdes SVG direkt geöffnet: keine Skripte, keine Nachladungen, isolierter Ursprung.
            response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
            return response
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self' 'nonce-{csp_nonce()}'; style-src 'self' 'unsafe-inline'; "
            "object-src 'self'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.get("/instruments/logos/<isin>")
    def instrument_logo(isin: str):
        """Logo aus dem lokalen Zwischenspeicher; nur beim ersten Abruf bzw. nach Ablauf fragt der Server Elbstream."""
        if normalize_isin(isin) != isin:
            abort(404)
        return logo_response((builtin_logo(isin) if logos.enabled else None) or logos.get(isin))

    @app.get("/banks/logos/<key>")
    def bank_logo(key: str):
        """V10-361: Banklogo aus dem lokalen Zwischenspeicher; Quelle ist die Webseite der Bank."""
        return logo_response(bank_logos.get(key))

    def logo_response(found):
        if found is None:
            abort(404)
        path, content_type = found
        response = send_file(path, mimetype=content_type, max_age=86400, conditional=True)
        response.headers["Cache-Control"] = "private, max-age=86400"
        return response

    note_activity = getattr(background, "note_user_activity", None)

    @app.before_request
    def share_connections_while_reading():
        # V10-446: nur Seitenaufrufe; Formulare und Uploads arbeiten wie bisher mit eigenen Verbindungen.
        if request.method in ("GET", "HEAD") and request.endpoint not in (None, "static", "health"):
            workflow.begin_page_reads()
            g.page_reads = True

    @app.teardown_request
    def release_connections(_error=None):
        if g.pop("page_reads", False):
            workflow.end_page_reads()

    @app.before_request
    def pause_historical_computation():
        # V10-375: solange Seiten geöffnet werden, ruht die historische Vorberechnung.
        if note_activity is not None and request.endpoint not in (None, "static", "health"):
            note_activity()

    @app.before_request
    def same_origin_uploads():
        if request.method != "POST":
            return None

        def parsed_origin(value: str | None, *, is_referer: bool = False):
            if not value:
                return None
            try:
                parsed = urlsplit(value)
                if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                    return False
                # Origin is serialized as scheme + authority only. Referer is
                # a full URL and legitimately includes the page path/query;
                # those parts do not participate in same-origin comparison.
                if not is_referer and (parsed.path or parsed.query or parsed.fragment):
                    return False
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                return parsed.scheme.casefold(), parsed.hostname.rstrip(".").casefold(), port
            except ValueError:
                return False

        expected = (request.scheme.casefold(), (urlsplit(f"//{request.host}").hostname or "").casefold().rstrip("."), urlsplit(f"//{request.host}").port or (443 if request.scheme == "https" else 80))
        origin_header = request.headers.get("Origin")
        referer_header = request.headers.get("Referer")
        origin = parsed_origin(origin_header) if origin_header is not None else None
        referer = parsed_origin(referer_header, is_referer=True) if referer_header is not None else None
        # Host validation is mandatory, including when a browser serializes an
        # opaque origin as "null" or omits both provenance headers.
        host = urlsplit(f"//{request.host}").hostname
        host = host.casefold().rstrip(".") if host else ""
        local_host = host in {"127.0.0.1", "localhost", "::1"}
        valid = expected is not False and local_host
        if origin_header not in (None, "", "null"):
            valid = valid and origin is not False
        if referer_header not in (None, "", "null"):
            valid = valid and referer is not False
        if origin_header not in (None, "", "null"):
            valid = valid and origin == expected
        if referer_header not in (None, "", "null"):
            valid = valid and referer == expected
        # Null or missing provenance is never itself trusted. A per-session
        # synchronizer token is required in those cases and also protects all
        # accepted upload posts.
        supplied_token = request.form.get("_csrf_token", "")
        # Flask's signed session cookie is the server-managed session boundary;
        # the token itself is stored in that session and compared in constant time.
        expected_token = session.get("v10_csrf_token", "")
        if not expected_token:
            valid = False
        else:
            valid = valid and hmac.compare_digest(supplied_token, expected_token)
        if origin_header in (None, "", "null") or referer_header in (None, "", "null"):
            valid = valid and bool(expected_token)
        if not valid:
            action = {
                "neu_market_cache_refresh": "Kurscache-Aktualisierung",
                "neu_rebuild_derived_balances": "Bestandsneuaufbau",
                "review_item": "Prüfentscheidung",
                "assign_section": "Kontenpflege",
                "commit_import": "Übernahme",
                "accept_all_candidates": "Prüfentscheidung",
                "discard_previews": "Importpflege",
                "delete_imports_route": "Importlöschung",
                "refresh_preview": "Übernahme",
                "save_account": "Kontenpflege",
                "bank_code_lookup": "Kontenpflege",
                "save_instrument_type": "Instrumentpflege",
                "save_instrument_ter": "Instrumentpflege",
                "save_instrument": "Instrumentpflege",
                "suggest_instrument": "Instrumentpflege",
                "instrument_suggestions": "Instrumentpflege",
                "apply_instrument_suggestions": "Instrumentpflege",
                "deactivate_account": "Kontenpflege",
                "rename_account": "Kontenpflege",
                "save_depot_cash_link": "Kontenpflege",
                "close_depot_cash_link": "Kontenpflege",
                "delete_account": "Kontenpflege",
                "record_opening": "Kontenpflege",
                "record_delivery": "Buchungspflege",
                "reimport_unsupported_route": "Upload",
                "delete_delivery": "Buchungspflege",
                "record_capital_action": "Buchungspflege",
                "revert_capital_action_route": "Buchungspflege",
                "pair_transfer_legs_route": "Buchungspflege",
                "resolve_unknown_quantities_route": "Buchungspflege",
                "confirm_transfer": "Buchungspflege",
                "set_income_tax": "Buchungspflege",
                "preview_rollback_route": "Rücknahme",
                "execute_rollback_route": "Rücknahme",
                "neu_background_settings_save": "Hintergrund",
                "neu_background_run": "Hintergrund",
                "upload_import": "Upload",
                "stage_document": "Upload",
                "folder_file_import": "Upload",
            }.get(request.endpoint, "Eingabe")
            app.logger.warning(
                "V10-Schreibaktion abgelehnt (%s, %s): Origin=%r Referer=%r Host=%r Vergleich=%r/%r Token=%s",
                action,
                request.endpoint,
                origin_header,
                referer_header,
                request.headers.get("Host"),
                origin,
                expected,
                bool(expected_token),
            )
            messages = {
                "Kurscache-Aktualisierung": "Aktualisierung abgelehnt: Bitte die lokale V10-Seite neu laden und erneut versuchen.",
                "Prüfentscheidung": "Prüfentscheidung abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Übernahme": "Übernahme abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Kontenpflege": "Kontenpflege abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Instrumentpflege": "Instrumentpflege abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig. "
                                    "Nach einem Neustart des Servers die Wertpapierseite neu laden und erneut speichern.",
                "Rücknahme": "Rücknahme abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Hintergrund": "Hintergrund-Aktion abgelehnt: Bitte die Seite neu laden und erneut versuchen.",
                "Bestandsneuaufbau": "Bestandsneuaufbau abgelehnt: Bitte die lokale Seite neu laden und erneut versuchen.",
                "Importpflege": "Verwerfen abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Importlöschung": "Löschen abgelehnt: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Buchungspflege": "Übertrag nicht verknüpft: lokale Herkunft oder sitzungsgebundener CSRF-Token ungültig.",
                "Upload": "Upload nur von der geöffneten lokalen V10-Seite erlaubt. Nach einem Neustart von Portman die Seite neu laden.",
                "Eingabe": "Nicht gespeichert: Diese Seite stammt aus einer früheren Programmsitzung. Bitte die Seite neu laden und die Eingabe wiederholen.",
            }
            abort(403, description=messages[action])

    @app.errorhandler(RequestEntityTooLarge)
    def upload_too_large(_error):
        if (request.content_length or 0) > MAX_REQUEST_BYTES:
            return index_error("Upload überschreitet die Grenze von 50 MiB je Anfrage.", 413)
        return index_error(f"Anfrage abgelehnt: zu viele Dateien auf einmal (höchstens {MAX_BATCH_FILES}) oder ein zu großes Formularfeld.", 413)

    @app.get("/health")
    def health():
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}

    docs_root = PACKAGE_ROOT / "docs"
    external_docs = {
        "Bankdokumente-Parserabdeckung.md": PACKAGE_ROOT.parent / "docs" / "Bankdokumente-Parserabdeckung.md",
        "Dataserver-Kursabruf.md": PACKAGE_ROOT.parent / "portman-dataserver" / "src" / "KURSABRUF.md",
    }
    # Die Datenserver-Dokumente verlinken einander; ohne sie führten diese Links ins Leere.
    external_docs.update({f"Dataserver-{'Kursabruf.md' if path.name == 'KURSABRUF.md' else path.name}": path
                          for path in sorted((PACKAGE_ROOT.parent / "portman-dataserver" / "src").glob("*.md"))})

    def documentation():
        return list_docs(docs_root, external_docs)

    def documentation_file(name):
        return find_doc(docs_root, name, external_docs)

    @app.get("/docs")
    def docs_page():
        """Projektdokumentation (nur lesend, nur Dateien direkt in docs/)."""
        return render_template("docs.html", docs=documentation(), doc=None,
                               branch=branch, commit=commit, profile=profile)

    @app.get("/docs/<name>")
    def doc_page(name: str):
        path = documentation_file(name)
        if path is None:
            return render_template("docs.html", docs=documentation(), doc=None, missing=True,
                                   branch=branch, commit=commit, profile=profile), 404
        if path.suffix.lower() == ".html":
            return redirect(url_for("doc_html", name=name), code=302)
        text = path.read_text(encoding="utf-8")
        sortable = name == "TASKS.md"
        in_file_order = sortable and request.args.get("reihenfolge") == "datei"
        if sortable and not in_file_order:
            text = sort_tasks(text, date.today())

        def doc_link(target):
            linked = linked_doc(docs_root, name, target, external_docs)
            return url_for("doc_page", name=linked) if linked else None
        doc = {"name": name, "sortable": sortable, "in_file_order": in_file_order, "title": next((item["title"] for item in documentation() if item["name"] == name), name),
               "html": render_markdown(text, doc_link)}
        return render_template("docs.html", docs=(), doc=doc, branch=branch, commit=commit, profile=profile)

    @app.get("/docs/<name>/ansicht")
    def doc_html(name: str):
        """HTML-Dokument isoliert ausliefern: Sandbox-CSP ohne Skripte und Nachladungen (wie Fremd-Logos)."""
        path = documentation_file(name)
        if path is None or path.suffix.lower() != ".html":
            abort(404, description="Dokument nicht gefunden")
        if name == REJECTED_IMPORT_DOC:
            try:
                rejections = workflow.list_import_rejections(2000)
            except (ApplicationError, AttributeError):
                rejections = ()
            return render_template("rejected_imports.html", rejections=rejections)
        text = path.read_text(encoding="utf-8")
        if 'data-punkt="' in text:
            # Abhakbare Checkliste: gespeicherte Haken einsetzen (Abhaken selbst auf /docs/<name>/haken).
            return Response(apply_ticks(text, load_ticks(ticks_file, name)), mimetype="text/html")
        return Response(path.read_bytes(), mimetype="text/html")

    ticks_file = checklist_file or PACKAGE_ROOT / "data" / "doku-haken.json"

    def checklist_or_404(name: str) -> list[dict]:
        path = documentation_file(name)
        items = checklist_items(path.read_text(encoding="utf-8")) if path is not None and path.suffix.lower() == ".html" else []
        if not items:
            abort(404, description="Keine abhakbare Checkliste")
        return items

    @app.get("/docs/<name>/<target>")
    def doc_neighbour(name: str, target: str):
        """Relative Links aus der HTML-Ansicht („TASKS.md“) zeigen im Browser unter /docs/<name>/ – auf das Dokument umleiten."""
        if documentation_file(name) is None or documentation_file(target) is None:
            abort(404, description="Dokument nicht gefunden")
        return redirect(url_for("doc_page", name=target), code=302)

    @app.get("/docs/<name>/haken")
    def doc_checklist(name: str):
        """Haken einer Checkliste setzen (normale Seite mit Formularschutz; die Dokumentansicht selbst ist ohne Formulare)."""
        items = checklist_or_404(name)
        ticks = load_ticks(ticks_file, name)
        for item in items:
            item["ticked"] = ticks.get(item["id"])
            item["ticked_text"] = german_date(item["ticked"]) if item["ticked"] else ""
        sections = []
        for item in items:
            if not sections or sections[-1][0] != item["section"]:
                sections.append((item["section"], []))
            sections[-1][1].append(item)
        return render_template("docs_haken.html", name=name, sections=sections, saved=request.args.get("gespeichert") == "1",
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
                               branch=branch, commit=commit, profile=profile)

    @app.post("/docs/<name>/haken")
    def doc_checklist_save(name: str):
        items = checklist_or_404(name)
        valid = {item["id"] for item in items if not item["done_in_document"]}
        save_ticks(ticks_file, name, set(request.form.getlist("punkt")), valid, date.today().isoformat())
        return redirect(url_for("doc_checklist", name=name, gespeichert=1), code=303)

    @app.get("/")
    def index():
        token = session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))
        retry_document_id = request.args.get("document_id", "").strip()
        retry_document_name = None
        if retry_document_id:
            try:
                retry_document_name = workflow.get_document_metadata(retry_document_id).name
            except ApplicationError:
                retry_document_id = ""
        return render_template("index.html", branch=branch, commit=commit, profile=profile, csrf_token=token,
                               max_batch_files=MAX_BATCH_FILES, retry_document_id=retry_document_id,
                               retry_document_name=retry_document_name)

    def index_error(message: str, status: int):
        return render_template("index.html", error=message, branch=branch, commit=commit, profile=profile,
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
                               retry_document_id="", retry_document_name=None, max_batch_files=MAX_BATCH_FILES), status

    def read_pdf(uploaded_file, prefix: str = "") -> tuple[bytes | None, str | None, int]:
        """Prüft eine hochgeladene Datei; liefert Inhalt oder eine verständliche Meldung mit HTTP-Status."""
        if Path(uploaded_file.filename.replace("\\", "/")).suffix.casefold() not in {".pdf", ".csv"}:
            return None, f"{prefix}Bitte eine Datei mit der Endung .pdf oder .csv auswählen.", 400
        content = uploaded_file.stream.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            return None, f"{prefix}PDF überschreitet die Grenze von 50 MiB.", 413
        if not content:
            return None, f"{prefix}Die ausgewählte Datei ist leer.", 400
        return content, None, 200

    def upload_status(error: ApplicationError) -> int:
        return 400 if error.code in {ErrorCode.VALIDATION_ERROR, ErrorCode.INVALID_DOCUMENT} else 500

    @app.post("/imports")
    def upload_import():
        """Eine oder mehrere PDFs in einer Anfrage (Weg ohne JavaScript); mehrere ergeben einen gemeinsamen Import."""
        uploaded_files = [value for value in request.files.getlist("pdf") if value and value.filename]
        if not uploaded_files:
            return index_error("Bitte eine PDF-Datei auswählen.", 400)
        if len(uploaded_files) > MAX_BATCH_FILES:
            return index_error(f"Höchstens {MAX_BATCH_FILES} PDF-Dateien je Import.", 400)
        contents = []
        for uploaded_file in uploaded_files:
            prefix = f"{uploaded_file.filename}: " if len(uploaded_files) > 1 else ""
            content, message, status = read_pdf(uploaded_file, prefix)
            if message:
                return index_error(message + (" Es wurde nichts importiert." if prefix else ""), status)
            contents.append((uploaded_file.filename, content))
        table = 1 if request.form.get("table_preview") == "1" else None
        try:
            password = request.form.get("pdf_password") or None
            uploaded = [(workflow.upload_document(DocumentUpload(name, content, password=password)).document.document_id, name)
                        for name, content in contents]
            document_ids = tuple(dict.fromkeys(document_id for document_id, _ in uploaded))
            choice = duplicate_choice(document_ids, table, names=dict(reversed(uploaded)))
            if choice is not None:
                return choice
            job = workflow.start_import(ImportStart(document_ids))
        except ApplicationError as error:
            return index_error(error.message, upload_status(error))
        return redirect(url_for("job_page", job_id=job.job_id, table=table), code=303)

    def folder_pairs(document_ids) -> tuple:
        """V10-130: „Dokument-ID|relativer Ordner“ aus dem Formular; nur für Belege dieses Imports. Normalisiert der Vertrag."""
        pairs = []
        for value in request.form.getlist("folder_of"):
            document_id, separator, folder = value.partition("|")
            if separator and document_id.strip() in document_ids and folder.strip():
                pairs.append((document_id.strip(), folder.strip()))
        return tuple(pairs)

    def upload_names(document_ids) -> dict[str, str]:
        """„Dokument-ID|Dateiname“ aus dem Formular: Name der gerade hochgeladenen Datei; nur für Belege dieses Imports."""
        names = {}
        for value in request.form.getlist("upload_name"):
            document_id, separator, name = value.partition("|")
            if separator and document_id.strip() in document_ids and name.strip():
                names.setdefault(document_id.strip(), name.strip())
        return names

    def duplicate_choice(document_ids, table=None, error=None, status=200, names=None):
        """Bereits importierte Belege: Auswahl „Überspringen“ oder „Überschreiben“ statt eines stillen Doppelimports.

        Nutzerbefund 1. Dezember 2026: Belege werden am Inhalt erkannt; der gespeicherte Name stammt vom ersten Hochladen.
        Daher zusätzlich der Name der gerade hochgeladenen Datei, damit gleiche Inhalte unter anderem Namen auffallen."""
        previous = workflow.find_previous_imports(tuple(document_ids))
        if not previous:
            return None
        previous_ids = {value.document_id for value in previous}
        names = names if names is not None else upload_names(tuple(document_ids))
        return render_template(
            "duplicate_import.html", previous=previous, document_ids=document_ids, folders=folder_pairs(tuple(document_ids)),
            upload_names=names,
            fresh_count=sum(1 for value in document_ids if value not in previous_ids),
            data_revision=current_data_revision(0), table=table, error=error,
            branch=branch, commit=commit, profile=profile,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
        ), status

    @app.post("/imports/duplicates")
    def resolve_duplicate_import():
        """„Neuen Import überspringen“ oder „Alten Import inklusive Buchungen überschreiben“ (über den Anwendungskern)."""
        document_ids = tuple(dict.fromkeys(value.strip() for value in request.form.getlist("document_id") if value.strip()))
        table = 1 if request.form.get("table_preview") == "1" else None
        choice = request.form.get("choice")
        if not document_ids or choice not in {"skip", "overwrite"}:
            return index_error("Keine Auswahl getroffen; es wurde nichts importiert.", 400)
        try:
            expected = int(request.form["expected_data_revision"])
        except (KeyError, ValueError):
            return index_error("Datenstand fehlt; es wurde nichts importiert.", 400)
        try:
            if choice == "skip":
                previous_ids = {value.document_id for value in workflow.find_previous_imports(document_ids)}
                remaining = tuple(value for value in document_ids if value not in previous_ids)
                if not remaining:
                    return redirect(url_for("imports_page", skipped=len(document_ids)), code=303)
                job = workflow.start_import(ImportStart(remaining, source_folders=folder_pairs(remaining)))
            else:
                report = workflow.overwrite_previous_imports(document_ids, expected)
                job = workflow.start_import(ImportStart(report.document_ids, source_folders=folder_pairs(tuple(report.document_ids))))
        except ApplicationError as error:
            if error.code in {ErrorCode.STALE_REVISION, ErrorCode.DEPENDENCY_CONFLICT}:
                retry = duplicate_choice(document_ids, table, error=error.message, status=409)
                if retry is not None:
                    return retry
            return index_error(error.message, 409 if error.code == ErrorCode.STALE_REVISION else upload_status(error))
        except sqlite3.OperationalError:
            current_app.logger.exception("Überspringen/Überschreiben: Datenbank belegt")
            message = ("Die Datenbank ist gerade belegt, vermutlich läuft noch ein Import. Bitte warten, bis er fertig ist, "
                       "und dann erneut wählen. Bereits ausgeführte Schritte stehen auf der Importseite.")
            retry = duplicate_choice(document_ids, table, error=message, status=503)
            return retry if retry is not None else index_error(message, 503)
        return redirect(url_for("job_page", job_id=job.job_id, table=table), code=303)

    @app.post("/documents")
    def stage_document():
        """Batch-Upload: eine PDF ablegen, noch ohne Import; die Startseite sammelt die Dokument-IDs."""
        uploaded_file = request.files.get("pdf")
        if uploaded_file is None or not uploaded_file.filename:
            return {"error": "Bitte eine PDF-Datei auswählen."}, 400
        content, message, status = read_pdf(uploaded_file)
        if message:
            return {"error": message}, status
        try:
            stored = workflow.upload_document(DocumentUpload(
                uploaded_file.filename, content, password=request.form.get("pdf_password") or None))
        except ApplicationError as error:
            return {"error": error.message}, upload_status(error)
        return {"document_id": stored.document.document_id, "name": uploaded_file.filename,
                "already_stored": stored.identical_content_already_stored}, 201

    @app.post("/imports/folder-file")
    def folder_file_import():
        """Verarbeitet eine Ordner-PDF als eigenen Import und übernimmt nur vollständig automatische Kandidaten."""
        uploaded_file = request.files.get("pdf")
        if uploaded_file is None or not uploaded_file.filename:
            return jsonify(status="rejected", reason="Keine PDF-Datei empfangen."), 400
        original_name = Path(uploaded_file.filename.replace("\\", "/")).name
        if not original_name or Path(original_name).suffix.casefold() != ".pdf":
            return jsonify(status="rejected", reason="Es werden nur PDF-Dateien verarbeitet."), 400

        raw_path = request.form.get("relative_path", "").replace("\\", "/")
        path_parts = [part for part in raw_path.split("/") if part and part not in {".", ".."}]
        if not path_parts or path_parts[-1] != original_name:
            path_parts = [*path_parts, original_name]
        source_path = "/".join(path_parts)
        source_folder = "/".join(path_parts[:-1]) or None
        parser_version = getattr(getattr(workflow, "parser", None), "package_version", None)
        digest = None
        import_id = None

        def reject(reason: str, *, status_code: int = 200):
            if import_id:
                try:
                    if workflow.get_commit_report(import_id) is None:
                        preview = workflow.get_import_preview(import_id)
                        workflow.discard_import(import_id, preview.revision)
                except ApplicationError:
                    pass
            entry = workflow.record_import_rejection(original_name, source_path, reason, parser_version, digest)
            return jsonify(status="rejected", name=original_name, reason=reason, rejection_id=entry.rejection_id,
                           rejection_url=url_for("doc_html", name=REJECTED_IMPORT_DOC)), status_code

        content, message, status = read_pdf(uploaded_file)
        if message:
            return reject(message, status_code=status)

        try:
            stored = workflow.upload_document(DocumentUpload(
                original_name, content, password=request.form.get("pdf_password") or None))
            document_id = stored.document.document_id
            digest = stored.document.sha256
            previous = workflow.find_previous_imports((document_id,))
            parser_update = workflow.new_parser_version_available(document_id)
            if any(value.status == "preview" for value in previous):
                return reject("Diese PDF ist bereits in einer offenen Importvorschau enthalten.")
            if parser_update is False:
                return reject("Diese PDF wurde bereits importiert; eine neuere Parser-Version ist nicht verfügbar.")

            job = workflow.start_import(ImportStart((document_id,), source_folders=((document_id, source_folder),) if source_folder else ()))
            import_id = job.import_id
            job = workflow.wait(job.job_id)
            documents = workflow.get_import_document_results(job.job_id)
            if len(documents) != 1:
                return reject("Der Parser hat kein eindeutiges Ergebnis für diese PDF geliefert.")
            document_result = documents[0]
            if document_result.status == "unsupported":
                return reject("Kein verfügbarer Parser unterstützt diese PDF.")
            # Geparste, prüfpflichtige und reine Informationsbelege sind gültige Parserergebnisse.
            # Ob sie übernommen werden können, entscheidet dieselbe Vorschau-Freigabe wie beim Einzelimport.
            if document_result.status not in {"parsed", "needs_review", "information"} or job.state != "needs_review":
                code = document_result.error_code.value if document_result.error_code else job.error_code.value if job.error_code else "PARSER_ERROR"
                details = "; ".join(dict.fromkeys(
                    message.strip() for message in document_result.warning_messages if message and message.strip()
                ))
                if details:
                    return reject(f"Die PDF konnte nicht fehlerfrei geparst werden ({code}): {details[:1000]}")
                return reject(f"Die PDF konnte nicht fehlerfrei geparst werden ({code}).")

            preview = workflow.get_import_preview(import_id)
            review = _review_items(workflow, preview)
            auto = _auto_actions(workflow, preview, review)
            summary = _preview_summary(preview, auto, review)
            stale_preview = preview.data_revision != current_data_revision(preview.data_revision)
            # Entspricht dem aktivierten „Übernehmen“-Knopf auf der Importseite: automatische Aktionen und
            # bereits vorhandene Einzelentscheidungen zählen mit; die normale Commit-Route ergänzt zulässige Autoannahmen.
            if stale_preview or summary["unresolved"] or summary["pending"] or summary["events"] == 0:
                return reject(
                    "Der Import wurde nicht automatisch übernommen, weil „Übernehmen“ in der Vorschau deaktiviert wäre "
                    f"(veraltet: {'ja' if stale_preview else 'nein'}, offene Sperren: {summary['unresolved']}, "
                    f"ohne Entscheidung: {summary['pending']}, Kandidaten: {summary['events']})."
                )
            report = workflow.commit_import(CommitImport(import_id, preview.revision, secrets.token_hex(16)))
            return jsonify(status="accepted", name=original_name, import_id=import_id,
                           job_url=url_for("job_page", job_id=job.job_id), event_count=len(report.created_event_ids),
                           parser_version=parser_version)
        except ApplicationError as error:
            return reject(f"Automatische Übernahme abgelehnt: {error.message}")
        except Exception:
            current_app.logger.exception("Automatischer Ordnerimport fehlgeschlagen (Datei=%s)", original_name)
            return reject("Die automatische Verarbeitung ist fehlgeschlagen.")

    @app.post("/imports/batch")
    def start_batch_import():
        """Gemeinsamen Import aus zuvor abgelegten PDFs starten: eine Vorschau, eine Übernahme, gemeinsam rücknehmbar."""
        document_ids = tuple(dict.fromkeys(value.strip() for value in request.form.getlist("document_id") if value.strip()))
        if not document_ids:
            return index_error("Keine gespeicherten PDF-Dateien für den Import übergeben.", 400)
        if len(document_ids) > MAX_BATCH_FILES:
            return index_error(f"Höchstens {MAX_BATCH_FILES} PDF-Dateien je Import.", 400)
        table = 1 if request.form.get("table_preview") == "1" else None
        try:
            choice = duplicate_choice(document_ids, table)
            if choice is not None:
                return choice
            job = workflow.start_import(ImportStart(document_ids, source_folders=folder_pairs(document_ids)))
        except ValueError as error:
            return index_error(f"Import nicht gestartet: {error}", 400)
        except ApplicationError as error:
            status = 404 if error.code == ErrorCode.NOT_FOUND else upload_status(error)
            return index_error(f"Import nicht gestartet: {error.message}", status)
        return redirect(url_for("job_page", job_id=job.job_id), code=303)

    @app.get("/jobs/<job_id>")
    def job_page(job_id: str):
        return render_job(job_id)

    @app.post("/jobs/<job_id>/auto-online")
    def auto_online_job(job_id: str):
        try:
            job = workflow.get_job(job_id)
            documents = workflow.get_import_document_results(job_id)
            if job.state != "needs_review" or not any((doc.plugin_id or "").startswith("online.") for doc in documents):
                return render_job(job_id, action_error="Keine offene Onlinevorschau vorhanden.", status=409)
            result, message = workflow.automatically_commit_online_import(job)
            flash(message)
            return redirect(url_for("job_page", job_id=result.job_id), code=303)
        except (ApplicationError, OnlineBankingError) as error:
            return render_job(job_id, action_error=str(error), status=409)

    @app.get("/imports/<import_id>/compare")
    def compare_candidates(import_id: str):
        """Zwei Kandidaten derselben Vorschau nebeneinander; nur lesend, eigene Fensterseite."""
        try:
            preview = workflow.get_import_preview(import_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        wanted = (request.args.get("a", ""), request.args.get("b", ""))
        presented = {view["candidate_id"]: view for view in _present_preview(workflow, preview)}
        if wanted[0] == wanted[1] or not all(candidate in presented for candidate in wanted):
            abort(404, description="Kandidaten nicht in dieser Vorschau gefunden")
        left, right = (presented[candidate] for candidate in wanted)
        rows = _compare_rows(left, right)
        return render_template("compare.html", left=left, right=right, rows=rows, import_id=import_id,
                               differences=sum(1 for row in rows if row["differs"]),
                               job_id=find_job_id(import_id),
                               branch=branch, commit=commit, profile=profile)

    @app.get("/jobs/<job_id>/table")
    def import_table(job_id: str):
        """Tabellarische Übersicht der Buchungskandidaten eines Imports; nur lesend, eigene Fensterseite."""
        try:
            job = workflow.get_job(job_id)
            documents = workflow.get_import_document_results(job_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        preview = None
        if job.state not in ("queued", "running"):
            try:
                preview = workflow.get_import_preview(job.import_id)
            except ApplicationError as error:
                if error.code != ErrorCode.NOT_FOUND:
                    abort(500, description=error.message)
        rows, open_checks = [], 0
        presented = _present_preview(workflow, preview) if preview else ()
        auto = _auto_actions(workflow, preview) if preview else {}
        for number, item in enumerate(presented, start=1):
            instrument = "; ".join(value["label"] for value in item["instruments"]) if item["instruments"] else ""
            ignored = item["decision"] == "ignore"
            if item["checks"]:
                open_checks += 1
            decision = item["decision_status"] or AUTO_ACTION_TABLE_LABELS.get(auto.get(item["candidate_id"]))
            base = {"number": number, "kind": item["kind"], "status": item["status"], "decision": decision,
                    "source": item["source_name"] or "",
                    "checks": item["checks"], "ignored": ignored}
            if not item["movements"]:
                date_value = next((value["value"] for value in item["dates"]), "Unbekannt")
                rows.append({**base, "date": date_value, "account": "–", "instrument": instrument or "–",
                             "amount": "–", "unit": "", "tone": ""})
                continue
            for movement in item["movements"]:
                quantity = movement["type"] == "Mengenbewegung"
                rows.append({**base, "date": movement["date"], "account": movement["account"],
                             "instrument": instrument if quantity else "",
                             "amount": movement["amount"], "unit": movement["unit"],
                             "tone": "" if quantity else amount_tone(movement["amount"])})
        return render_template(
            "import_table.html", job=job, documents=tuple(value.name for value in documents), rows=tuple(rows),
            candidates=len(presented), open_checks=open_checks, status_labels=STATUS_LABELS,
            branch=branch, commit=commit, profile=profile,
        )

    def render_job(job_id: str, *, action_error: str | None = None, status: int = 200):
        try:
            job = workflow.get_job(job_id)
            documents = workflow.get_import_document_results(job_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        try:
            preview = workflow.get_import_preview(job.import_id)
        except ApplicationError as error:
            if error.code != ErrorCode.NOT_FOUND:
                abort(500, description=error.message)
            preview = None
        commit_report = None
        try:
            raw_report = workflow.get_commit_report(job.import_id)
            commit_report = raw_report
        except (sqlite3.Error, NameError):
            commit_report = None
        retained = remaining_after_rollback(job.import_id, commit_report) if commit_report else None
        review = _review_items(workflow, preview) if preview and not commit_report else {}
        auto = _auto_actions(workflow, preview, review) if preview else {}
        stale_preview = bool(preview and not commit_report and job.state == "needs_review"
                             and preview.data_revision != current_data_revision(preview.data_revision))
        return render_template(
            "job.html",
            job=job,
            job_duration=_duration_text(job.read_seconds),
            documents=documents,
            preview=_present_preview(workflow, preview) if preview else (),
            document_warnings=_document_warning_views(preview) if preview and not commit_report else (),
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            has_preview=preview is not None,
            preview_revision=preview.revision if preview else 0,
            summary=_preview_summary(preview, auto, review) if preview else {"events": 0, "cash": 0, "quantity": 0, "unresolved": 0, "undecided": 0,
                                                                     "auto_accept": 0, "pending": 0},
            groups=_candidate_groups(preview, auto, review) if preview and not commit_report else {},
            open_candidates=_open_candidates(preview, auto, review) if preview and not commit_report else {},
            depot_options=depot_options() if preview and not commit_report else (),
            report_sections=_report_section_views(preview, all_accounts()) if preview and not commit_report else (),
            account_section_chains=_account_section_chain_views(preview, all_accounts()) if preview and not commit_report else (),
            statement_gaps=gap_views(lambda: workflow.get_import_statement_gaps(job.import_id), all_accounts) if preview else (),
            commit_report=commit_report,
            retained=retained,
            stale_preview=stale_preview,
            show_table_link=request.args.get("table") == "1",
            discard_available=discard_function() is not None,
            can_discard=bool(preview and not commit_report and job.state == "needs_review"),
            bulk=_bulk_summary(preview, auto, review) if preview else {"ready": 0, "others": 0, "snapshots": 0, "unmatched": 0, "links": 0},
            bulk_accepted=request.args.get("accepted", type=int),
            bulk_ignored=request.args.get("ignored", type=int),
            cleared=request.args.get("cleared", type=int),
            data_revision=current_data_revision(0) if retained and retained["manual"] else None,
            action_error=action_error,
            status_labels=STATUS_LABELS,
            branch=branch,
            commit=commit,
            profile=profile,
        ), status

    def discard_function():
        """discard_import(import_id, expected_revision) laut Anwendungsvertrag; fehlt sie (älterer Kern), nur Hinweis."""
        return getattr(workflow, "discard_import", None)

    def discard_one(import_id: str, expected_revision: int | None = None) -> None:
        if expected_revision is None:
            expected_revision = workflow.get_import_preview(import_id).revision
        discard_function()(import_id, expected_revision)

    def delete_function():
        """Kernvertrag delete_imports(import_ids, expected_data_revision) -> int (docs/Schnittstelle.md).

        Löscht atomar Importhistorie, Job, Belegzuordnungen und Rücknahmeberichte zurückgenommener,
        verworfener oder fehlgeschlagener Importe; interne Belegkopien nur ohne verbleibende Verweise.
        Fehlt die Methode (älterer Kern), zeigt die Oberfläche nur einen Hinweis.
        """
        return getattr(workflow, "delete_imports", None)

    def was_rolled_back(import_id: str) -> bool:
        """Zurückgenommen laut Importliste; gefiltert gelesen, denn die ganze Liste kostet bei Tausenden Importen Sekunden."""
        pages = all_pages(lambda cursor, limit: workflow.search_imports(cursor=cursor, limit=limit, status="rolled_back"))
        return any(item.import_id == import_id for item in pages)

    def remaining_after_rollback(import_id: str, report) -> dict | None:
        """V10-112: Nach Rücknahme noch vorhandene Vorgänge des Imports (z. B. durch manuelle Einordnung geschützt)."""
        try:
            if not was_rolled_back(import_id):
                return None
        except ApplicationError:
            return None
        events = []
        # SQLite-Variante liefert den gespeicherten Bericht als Mapping, der Vertrag als CommitReport.
        event_ids = report.get("event_ids", ()) if isinstance(report, dict) else report.event_ids
        for event_id in event_ids:
            try:
                summary = workflow.get_transaction(event_id).summary
            except ApplicationError:
                continue
            events.append({"event_id": event_id, "date": summary.booking_date.isoformat(),
                           "description": short_description(summary.description, summary.kind)[0],
                           "classification": CASH_FLOW_LABELS.get(summary.cash_flow_classification, summary.cash_flow_classification),
                           "manual": getattr(summary, "cash_flow_source", None) == "manual"})
        return {"events": tuple(events), "manual": sum(1 for item in events if item["manual"])}

    def current_data_revision(fallback: int) -> int:
        """Aktueller Datenstand über die Anwendungsschnittstelle; ohne Antwort keine Warnung."""
        try:
            return import_head().data_revision
        except ApplicationError:
            return fallback

    def import_head():
        """Neueste Importzeile mit Datenstand und Anzahl offener Importe; je Seitenaufruf einmal gelesen."""
        return _request_memo("import_head", None, lambda: workflow.list_imports(None, 1))

    def render_import_error(import_id: str, message: str, status: int):
        """Fehler einer Schreibaktion auf der Importseite selbst anzeigen statt als nackte Fehlerseite."""
        try:
            job_id = find_job_id(import_id)
        except Exception:
            job_id = None
        if not job_id:
            abort(404, description="Import nicht gefunden")
        return render_job(job_id, action_error=message, status=status)

    @app.post("/imports/<import_id>/review")
    def review_item(import_id: str):
        try:
            preview = workflow.get_import_preview(import_id)
            candidate_id = request.form.get("candidate_id", "")
            candidate = next((item for item in preview.items if item.candidate_id == candidate_id), None)
            if candidate is None:
                abort(404, description="Vorschaukandidat nicht gefunden")
            action = request.form.get("decision", "")
            if action not in {"accept", "accept_unmatched", "link", "ignore"}:
                abort(400, description="Ungültige Prüfentscheidung")
            pair = request.form.get("reversal_pair", "")
            if action == "link" and pair:
                # V10-75: Storno mit Originalgutschrift und tatsächlicher Belastung; Gültigkeit prüft der Kern erneut.
                original_id, _, cash_id = pair.partition("|")
                offered = {(value.original_event_id, value.cash_event_id)
                           for value in workflow.list_dividend_reversal_targets(import_id, candidate_id)}
                if (original_id, cash_id) not in offered:
                    return render_import_error(import_id, "Prüfentscheidung nicht gespeichert: Das gewählte Paar ist nicht mehr bestätigbar.", 400)
                resolve_without_race(import_id, preview, candidate, ConflictDecision(candidate_id, "link", target_id=original_id,
                                                                                     candidate_revision=candidate.revision,
                                                                                     related_event_id=cash_id))
                return review_result_redirect(import_id)
            if action == "accept_unmatched":
                if not _is_finanzreport_row(candidate) and not candidate.conflicts:
                    return render_import_error(import_id, "Prüfentscheidung nicht gespeichert: „Als neue Buchung übernehmen“ gibt es nur für referenzlose Finanzreportzeilen.", 400)
                blocker = _unmatched_blocker(candidate)
                if blocker and candidate.conflicts:
                    # Gleiche Zeilen im selben Beleg: erlaubt ist, was der Kern ausdrücklich anbietet.
                    state = _review_items(workflow, preview).get(candidate_id)
                    if state is not None and "accept_unmatched" in state.allowed_actions:
                        blocker = None
                if blocker:
                    return render_import_error(import_id, f"Prüfentscheidung nicht gespeichert: {blocker}", 400)
            elif _is_finanzreport_row(candidate) and action == "link" and not candidate.conflicts:
                return render_import_error(import_id, "Prüfentscheidung nicht gespeichert: Für diese Zeile gibt es keinen bestehenden Vorgang zum Zuordnen.", 400)
            elif _is_baader_trade(candidate) and action != "ignore" and not (action == "link" and _baader_linkable(candidate)):
                return render_import_error(import_id, "Prüfentscheidung nicht gespeichert: Eine Baader-Abrechnung lässt sich nur als Zweitbeleg "
                                           "einer passenden vorhandenen Kauf-/Verkaufsbuchung zuordnen oder ignorieren.", 400)
            elif candidate.review_status in IGNORE_ONLY_STATUSES and action != "ignore" and not (_is_finanzreport_row(candidate) and action == "link") \
                    and not _is_baader_trade(candidate):
                # V10-99: erlaubt ist, was der Kern-Reviewzustand anbietet; ohne lesbaren Zustand nur „Ignorieren“.
                state = _review_items(workflow, preview).get(candidate_id)
                if state is None or action not in state.allowed_actions:
                    reason = state.blocker_message if state is not None and state.blocker_message else "Dieser Vorgangstyp ist nicht zur Übernahme freigegeben"
                    return render_import_error(import_id, f"Prüfentscheidung nicht gespeichert: {reason}; nur „Ignorieren“ ist möglich.", 400)
            target_id = None
            if action == "link":
                # V10-51: nur ein angebotenes Ziel; bei mehreren muss der Nutzer ausdrücklich wählen.
                targets = _link_target_ids(candidate)
                chosen = request.form.get("target_id", "").strip()
                if chosen and chosen not in targets:
                    return render_import_error(import_id, "Prüfentscheidung nicht gespeichert: Die gewählte Zielbuchung gehört nicht zu diesem Kandidaten.", 400)
                if not chosen and len(targets) > 1:
                    return render_import_error(import_id, "Prüfentscheidung nicht gespeichert: Mehrere mögliche Zielbuchungen – bitte genau eine auswählen.", 400)
                target_id = chosen or (targets[0] if targets else None)
            resolve_without_race(import_id, preview, candidate,
                                 ConflictDecision(candidate_id, action, target_id=target_id, candidate_revision=candidate.revision))
            return review_result_redirect(import_id)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            return render_import_error(import_id, f"Prüfentscheidung nicht gespeichert: {error.message}", 409 if error.code == ErrorCode.STALE_REVISION else 400)

    def review_result_redirect(import_id: str):
        """Nach einer Entscheidung zur nächsten offenen Kachel springen; erledigte Kandidaten sind nicht mehr dargestellt."""
        action = request.form.get("decision")
        feedback = {
            "accept": "Kandidat angenommen",
            "accept_unmatched": "Als neue Buchung angenommen",
            "ignore": "Kandidat ignoriert",
            "link": "Als Ergänzungsbeleg zugeordnet",
        }
        message = f"Prüfentscheidung gespeichert: {feedback.get(action, 'Entscheidung gespeichert')}. Noch nicht gebucht; Übernahme erfolgt separat."
        if action in {"accept", "accept_unmatched"}:
            candidate_id = request.form.get("candidate_id", "")
            candidate = next((item for item in workflow.get_import_preview(import_id).items
                              if item.candidate_id == candidate_id), None)
            warning_messages = tuple(value.message for value in candidate.warnings if value.severity == "WARNING") if candidate else ()
            if warning_messages:
                message += " Hinweis: " + " · ".join(warning_messages)
        flash(message)
        job_id = find_job_id(import_id)
        preview = workflow.get_import_preview(import_id)
        review = _review_items(workflow, preview)
        open_ids = _open_candidates(preview, _auto_actions(workflow, preview, review), review)
        next_candidate = next(iter(open_ids), None)
        anchor = f"candidate-{next_candidate}" if next_candidate else "commit-area"
        return redirect(url_for("job_page", job_id=job_id, _anchor=anchor), code=303)

    def resolve_without_race(import_id: str, preview, candidate, decision: ConflictDecision) -> None:
        """Prüfentscheidung speichern; eine gleichzeitige Entscheidung zu einem anderen Kandidaten führt nicht zum Fehler.

        Die Vorschau-Revision ändert sich mit jeder Entscheidung. Wird sie zwischen Lesen und Speichern von einer anderen
        Anfrage erhöht, liest die Route frisch: Dieselbe Entscheidung ist schon gespeichert → erledigt. Ist dieser Kandidat
        unverändert (gleiche Kandidatenrevision, gleicher Datenstand, noch ohne Entscheidung), genau ein neuer Versuch;
        der Kern prüft dabei erneut. Sonst bleibt die Ablehnung bestehen.
        """
        try:
            workflow.resolve_import_item(import_id, decision, preview.revision)
            return
        except ApplicationError as error:
            if error.code != ErrorCode.STALE_REVISION:
                raise
            fresh = workflow.get_import_preview(import_id)
            existing = next((value.decision for value in fresh.decisions if value.candidate_id == decision.candidate_id), None)
            if existing is not None:
                if (existing.decision, existing.target_id, existing.related_event_id) == \
                        (decision.decision, decision.target_id, decision.related_event_id):
                    return
                raise
            current = next((item for item in fresh.items if item.candidate_id == decision.candidate_id), None)
            if current is None or current.revision != candidate.revision or fresh.data_revision != preview.data_revision:
                raise
            workflow.resolve_import_item(import_id, decision, fresh.revision)

    @app.post("/imports/<import_id>/accept-all")
    def accept_all_candidates(import_id: str):
        """Alle bereiten Kandidaten der angezeigten Vorschauversion annehmen; jede Entscheidung über die Anwendungsschnittstelle."""
        try:
            preview = workflow.get_import_preview(import_id)
            expected = int(request.form.get("preview_revision", "-1"))
        except ValueError:
            abort(400, description="Ungültige Vorschauversion")
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            raise
        if preview.revision != expected:
            return render_import_error(import_id, "Nicht angenommen: Die Vorschau hat sich seit dem Laden der Seite geändert. Bitte die Kandidaten erneut prüfen.", 409)
        mode = request.form.get("mode")
        unmatched = mode == "unmatched"
        accepted = ignored = 0
        review = _review_items(workflow, preview) if mode in {"all", "ignore", "link"} else {}
        if mode == "all":
            decisions = tuple(ConflictDecision(candidate.candidate_id, action, candidate_revision=candidate.revision)
                              for candidate, action in _bulk_decisions(preview, review))
        elif mode == "link":
            decisions = tuple(ConflictDecision(candidate.candidate_id, "link", target_id=target, candidate_revision=candidate.revision)
                              for candidate, target in _bulk_links(preview, review))
        elif mode == "ignore":
            candidates = _bulk_ignorable(preview)
            decisions = tuple(ConflictDecision(candidate.candidate_id, "ignore", candidate_revision=candidate.revision)
                              for candidate in candidates)
        elif unmatched:
            candidates = _bulk_unmatched(preview, _auto_actions(workflow, preview))
            decisions = tuple(ConflictDecision(candidate.candidate_id, "accept_unmatched", candidate_revision=candidate.revision)
                              for candidate in candidates)
        elif mode == "snapshots":
            # V10-99: Depotbestände laut Report nur, soweit der Kern „Annehmen“ ohne weitere Klärung erlaubt.
            candidates = _bulk_snapshots(preview, _review_items(workflow, preview))
            decisions = tuple(ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision)
                              for candidate in candidates)
        else:
            candidates = _bulk_acceptable(preview, _review_items(workflow, preview))
            decisions = tuple(ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision)
                              for candidate in candidates)
        try:
            if decisions:
                preview = workflow.resolve_import_items(import_id, decisions, preview.revision)
            accepted = sum(value.decision != "ignore" for value in decisions)
            ignored = sum(value.decision == "ignore" for value in decisions)
        except ApplicationError as error:
            return render_import_error(import_id, f"Sammelannahme abgebrochen: {error.message}",
                                       409 if error.code == ErrorCode.STALE_REVISION else 400)
        job_id = find_job_id(import_id)
        return redirect(url_for("job_page", job_id=job_id, accepted=accepted, ignored=ignored, _anchor="commit-area"), code=303)

    @app.get("/imports/<import_id>")
    def job_by_import(import_id: str):
        try:
            row = find_job_id(import_id)
        except Exception:
            row = None
        if not row:
            abort(404, description="Import nicht gefunden")
        return redirect(url_for("job_page", job_id=row), code=302)

    @app.post("/imports/<import_id>/commit")
    def commit_import(import_id: str):
        try:
            revision = int(request.form.get("preview_revision", "0"))
            preview = workflow.get_import_preview(import_id)
            if preview.revision == revision:
                # Nutzerentscheidung 9. November 2026: vollständige, konfliktfreie Kandidaten ohne Entscheidung beim Übernehmen
                # automatisch annehmen; jede Annahme läuft über resolve_import_item, der Kern prüft beim Buchen erneut.
                candidates = _bulk_acceptable(preview, _review_items(workflow, preview))
                decisions = tuple(ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision)
                                  for candidate in candidates)
                if decisions:
                    preview = workflow.resolve_import_items(import_id, decisions, preview.revision)
                revision = preview.revision
            workflow.commit_import(CommitImport(import_id, revision, request.form.get("request_id", "")))
            return redirect(url_for("job_by_import", import_id=import_id), code=303)
        except (ValueError, ApplicationError) as error:
            if isinstance(error, ApplicationError) and error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            status = 409 if isinstance(error, ApplicationError) and error.code in {ErrorCode.STALE_REVISION, ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT} else 400
            message = error.message if isinstance(error, ApplicationError) else "Ungültige Übernahmeanfrage"
            if isinstance(error, ApplicationError) and error.code == ErrorCode.STALE_REVISION:
                message = f"{STALE_PREVIEW_TEXT} ({message})"
            return render_import_error(import_id, f"Übernahme nicht ausgeführt: {message}", status)

    def depot_options():
        """Aktive Depots zur Auswahl; Wert trägt die erwartete Revision für save_account."""
        return tuple(
            {"value": f"{account.account_id}|{account.revision}", "account_id": account.account_id,
             "label": account.name + (f" · {account.institution}" if account.institution else ""),
             "numbers": ", ".join(item.value for item in account.identifiers if item.identifier_type.casefold() == "depot_number")}
            for account in sorted(all_accounts(), key=lambda value: value.name.casefold())
            if account.kind == "position" and account.subtype == "depot" and account.active)

    @app.post("/imports/<import_id>/assign-depot")
    def assign_depot(import_id: str):
        """Belegte Depotnummer dauerhaft am gewählten Depot speichern (Kennung) und Vorschau neu erstellen."""
        try:
            job_id = find_job_id(import_id)
        except Exception:
            job_id = None
        if not job_id:
            abort(404, description="Import nicht gefunden")
        candidate_id = request.form.get("candidate_id", "")
        raw = request.form.get("depot", "")
        try:
            preview = workflow.get_import_preview(import_id)
        except ApplicationError as error:
            return render_job(job_id, action_error=f"Depot nicht zugeordnet: {error.message}", status=400)
        item = next((value for value in preview.items if value.candidate_id == candidate_id), None)
        target = _depot_assignment(item) if item is not None else None
        if target is None or not target["context"]:
            return render_job(job_id, action_error="Depot nicht zugeordnet: Dieser Kandidat hat keine zuordenbare Depotnummer.", status=400)
        account_id, _, raw_revision = raw.partition("|")
        try:
            expected = int(raw_revision)
        except ValueError:
            return render_job(job_id, action_error="Depot nicht zugeordnet: Bitte ein vorhandenes Depot auswählen.", status=400)
        try:
            # V10-100: Nummer, Bankkontext, Depotart und Eindeutigkeit prüft die Anwendungsmethode.
            workflow.assign_depot_number(import_id, candidate_id, account_id, expected)
        except ApplicationError as error:
            stale = error.code == ErrorCode.STALE_REVISION
            message = "Das Depot wurde inzwischen geändert; bitte Seite neu laden." if stale else error.message
            status = 409 if stale or error.code == ErrorCode.SOURCE_CONFLICT else 400
            return render_job(job_id, action_error=f"Depot nicht zugeordnet: {message}", status=status)
        return refresh_preview(import_id)

    @app.post("/imports/<import_id>/clear-classifications")
    def clear_import_classifications(import_id: str):
        """V10-112: alle manuellen Einordnungen der nach Rücknahme verbliebenen Buchungen eines Imports aufheben.

        Je Vorgang ein Kernaufruf mit dem jeweils zurückgegebenen Datenstand; der erste prüft den Stand der Seite.
        Übertragspaare hebt der Kern beidseitig auf, deshalb wird vor jedem Aufruf neu gelesen.
        """
        if not hasattr(workflow, "clear_cash_flow_classification"):
            abort(501, description="Einordnung aufheben ist im Datenkern noch nicht verfügbar.")
        try:
            expected = int(request.form.get("expected_data_revision", ""))
        except ValueError:
            abort(400, description="Ungültiger Datenstand")
        job_id = find_job_id(import_id)
        if not job_id:
            abort(404, description="Import nicht gefunden")
        report = workflow.get_commit_report(import_id)
        retained = remaining_after_rollback(import_id, report) if report else None
        if retained is None:
            return render_job(job_id, action_error="Bestätigungen gesammelt aufheben geht nur bei zurückgenommenen Importen.", status=400)
        cleared = 0
        for item in retained["events"]:
            try:
                if getattr(workflow.get_transaction(item["event_id"]).summary, "cash_flow_source", None) != "manual":
                    continue  # z. B. als Gegenseite eines bereits aufgehobenen Übertrags miterledigt
                expected = workflow.clear_cash_flow_classification(ClearCashFlowClassificationInput(item["event_id"], expected))
            except ApplicationError as failure:
                stale = failure.code == ErrorCode.STALE_REVISION
                reason = "Die Daten haben sich inzwischen geändert; bitte Seite neu laden." if stale else failure.message
                prefix = f"Nach {cleared} aufgehobenen Bestätigungen abgebrochen: " if cleared else "Keine Bestätigung aufgehoben: "
                return render_job(job_id, action_error=prefix + reason, status=409 if stale else 400)
            cleared += 1
        return redirect(url_for("job_page", job_id=job_id, cleared=cleared) + "#retained-after-rollback", code=303)

    @app.post("/imports/<import_id>/assign-section")
    def assign_section(import_id: str):
        """Kontoabschnitt eines historischen Finanzreports am gewählten Geldkonto merken und Vorschau neu erstellen."""
        try:
            job_id = find_job_id(import_id)
        except Exception:
            job_id = None
        if not job_id:
            abort(404, description="Import nicht gefunden")
        account_id, _, raw_revision = request.form.get("account", "").partition("|")
        try:
            expected = int(raw_revision)
        except ValueError:
            return render_job(job_id, action_error="Konto nicht zugeordnet: Bitte ein vorhandenes Geldkonto auswählen.", status=400)
        try:
            workflow.assign_report_section(import_id, request.form.get("candidate_id", ""), account_id, expected)
        except ApplicationError as error:
            stale = error.code == ErrorCode.STALE_REVISION
            message = "Das Konto wurde inzwischen geändert; bitte Seite neu laden." if stale else error.message
            status = 409 if stale or error.code == ErrorCode.SOURCE_CONFLICT else 404 if error.code == ErrorCode.NOT_FOUND else 400
            return render_job(job_id, action_error=f"Konto nicht zugeordnet: {message}", status=status)
        return refresh_preview(import_id)

    @app.post("/imports/<import_id>/refresh")
    def refresh_preview(import_id: str):
        """Dieselben gespeicherten Belege mit aktuellem Datenstand neu einlesen; der alte Import bleibt unverändert."""
        try:
            job_id = find_job_id(import_id)
        except Exception:
            job_id = None
        if not job_id:
            abort(404, description="Import nicht gefunden")
        try:
            job = workflow.get_job(job_id)
            if workflow.get_commit_report(import_id) is not None or job.state != "needs_review":
                return render_job(job_id, action_error="Vorschau nicht neu erstellt: Dieser Import ist nicht mehr offen.", status=409)
            document_ids = tuple(dict.fromkeys(item.document_id for item in workflow.get_import_document_results(job_id) if item.document_id))
            if not document_ids:
                return render_job(job_id, action_error="Vorschau nicht neu erstellt: Keine gespeicherten Belege gefunden.", status=400)
            new_job = workflow.start_import(ImportStart(document_ids))
        except ApplicationError as error:
            return render_job(job_id, action_error=f"Vorschau nicht neu erstellt: {error.message}", status=400)
        return redirect(url_for("job_page", job_id=new_job.job_id), code=303)

    def all_pages(list_page):
        """Stammdaten sind klein: alle Seiten über den stabilen Cursor der Anwendungsschicht laden."""
        items, cursor = [], None
        while True:
            page = list_page(cursor, 500)
            items.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                return tuple(items)

    def all_accounts():
        return all_pages(workflow.list_accounts)

    @app.get("/overview")
    def overview_page():
        today = date.today()
        try:
            as_of = date.fromisoformat(request.args.get("date", "")) if request.args.get("date") else today
        except ValueError:
            as_of, date_error = today, "Ungültiges Datum; es wird heute angezeigt."
        else:
            date_error = None
        step = request.args.get("step", "month")
        if step not in dict(STEPS):
            step = "month"
        anchor = parse_anchor(request.args.get("anchor"), as_of)
        navigation = {
            "previous": url_for("overview_page", date=shift(as_of, step, -1, anchor).isoformat(), step=step, anchor=anchor),
            "next": url_for("overview_page", date=shift(as_of, step, 1, anchor).isoformat(), step=step, anchor=anchor),
            "today": url_for("overview_page", date=today.isoformat(), step=step),
            "steps": tuple((value, label, url_for("overview_page", date=as_of.isoformat(), step=value, anchor=anchor)) for value, label in STEPS),
        }
        context = {"as_of": as_of.isoformat(), "step": step, "navigation": navigation, "error": date_error, "notice": None,
                   "groups": (), "data_revision": None, "branch": branch, "commit": commit, "profile": profile,
                   "cash_tiles": (), "position_tile": None, "depot_tiles": (), "imports_summary": recent_imports_summary()}
        # Stände ausschließlich über get_overview(as_of) aus dem Anwendungsvertrag (Bestandsindex, V10-19 bis V10-21).
        get_overview = getattr(workflow, "get_overview", None)
        if get_overview is None:
            context["notice"] = "Stichtagsübersicht noch nicht verfügbar: Der Bestandsindex (V10-19 bis V10-21) ist im Datenkern noch nicht umgesetzt."
            return render_template("overview.html", **context)
        try:
            overview = get_overview(as_of)
            nonzero = get_overview(as_of, include_zero=False)
        except ApplicationError as error:
            context["error"] = error.message
            return render_template("overview.html", **context), 400
        accounts = {account.account_id: account for account in all_accounts()}
        instruments = {}
        # Stammdaten aller Zeilen mit einem Aufruf statt einer Verbindung je Wertpapier (30.11.2026).
        wanted = tuple(dict.fromkeys(line.instrument_id for line in overview.lines if line.instrument_id))
        masters = ({item.instrument_id: item for item in workflow.get_instruments(wanted)}
                   if wanted and getattr(workflow, "get_instruments", None) is not None else {})
        groups = {}
        for line in overview.lines:
            if line.instrument_id and line.instrument_id not in instruments:
                try:
                    found = masters.get(line.instrument_id) or workflow.get_instrument(line.instrument_id)
                    isin = normalize_isin(found.isin)
                    instruments[line.instrument_id] = (found.name, url_for("instrument_logo", isin=isin) if isin else None)
                except ApplicationError:
                    instruments[line.instrument_id] = (f"Instrument {line.instrument_id[:8]}", None)
            account = accounts.get(line.account_id)
            if account is not None and not account.active:
                continue
            group = groups.setdefault(line.account_id, {
                "account_id": line.account_id,
                "name": account.name if account else f"Konto {line.account_id[:8]}",
                "type": SUBTYPE_LABELS.get(account.subtype, account.subtype) if account else "",
                "active": account.active if account else True,
                "institution": account.institution if account else None,
                "lines": [],
            })
            group["lines"].append({
                "unit": instruments[line.instrument_id][0] if line.instrument_id else (line.currency or ""),
                "logo_url": instruments[line.instrument_id][1] if line.instrument_id else None,
                "is_quantity": line.instrument_id is not None,
                # Nur negative Stände hervorheben; positive Bestände sind der Normalfall.
                "tone": "negative" if line.value is not None and amount_tone(line.value.text) == "negative" else "",
                # Fehlend ist unbekannt, nicht null.
                "value": line.value.text if line.value is not None else "Unbekannt",
                "completeness": {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}.get(line.completeness, line.completeness),
                "flag": line.completeness != "complete",
            })
        # Auch aktive Konten ohne Eintrag im Bestandsindex anzeigen. Für Geldkonten bleibt der Stand unbekannt.
        for account in accounts.values():
            if not account.active or account.account_id in groups:
                continue
            lines = ([{"unit": account.currency or "", "logo_url": None, "is_quantity": False,
                       "tone": "", "value": "Unbekannt", "completeness": "kein Stand erfasst", "flag": True}]
                     if account.kind == "cash" else [])
            groups[account.account_id] = {"account_id": account.account_id, "name": account.name,
                                          "type": SUBTYPE_LABELS.get(account.subtype, account.subtype),
                                          "active": True, "institution": account.institution, "lines": lines}
        context["groups"] = tuple(sorted(groups.values(), key=lambda value: (not value["active"], value["name"].casefold())))
        context["data_revision"] = overview.data_revision
        active_groups = [group for group in context["groups"] if group["active"]]
        # Kacheln zeigen vorhandene Stände je Konto; keine Summen über Konten (keine Finanzregel in der Oberfläche).
        context["cash_tiles"] = tuple(
            {"account_id": group["account_id"], "name": group["name"], "institution": group["institution"], **line}
            for group in active_groups for line in group["lines"] if not line["is_quantity"]
        )
        active_ids = {group["account_id"] for group in active_groups}
        positions = [line for line in nonzero.lines if line.instrument_id is not None and line.account_id in active_ids]
        if positions:
            context["position_tile"] = {
                "count": len(positions),
                "depots": len({line.account_id for line in positions}),
                "unknown": sum(1 for line in positions if line.completeness != "complete"),
            }
        context["depot_tiles"] = depot_value_tiles(as_of, tuple(dict.fromkeys(line.account_id for line in positions)), accounts)
        return render_template("overview.html", **context)

    def depot_value_tiles(as_of: date, depot_ids: tuple, accounts: dict) -> tuple:
        """Kurswert je Depot laut Finanzreport aus DepotHoldings.totals (keine Kurse, keine Rechnung in der GUI)."""
        if getattr(workflow, "get_depot_holdings", None) is None:
            return ()
        tiles = []
        for depot_id in depot_ids:
            try:
                holdings = cached_depot_holdings(as_of, (depot_id,))
            except ApplicationError:
                continue
            report_dates = [item.report_as_of for item in holdings.items if item.report_as_of]
            for total in getattr(holdings, "totals", ()):
                if total.metric != "market_value":
                    continue
                account = accounts.get(depot_id)
                tiles.append({
                    "account_id": depot_id, "name": account.name if account else f"Depot {depot_id[:8]}",
                    "value": total.amount.text if total.amount is not None else "Unbekannt", "currency": total.currency or "",
                    "report_as_of": max(report_dates).isoformat() if report_dates else None,
                    "flag": total.completeness != "complete", "unavailable": total.unavailable_count,
                })
        return tuple(tiles)

    def classic_shared_page(endpoint):
        """Die vorhandenen Fachseiten, die auch aus der bisherigen Oberfläche aufrufbar sind."""
        return endpoint in {"neu_depot_reconciliation_page",
                            "neu_onlineabruf_page", "neu_market_cache", "neu_tax_page"}

    @app.template_global()
    def classic_only_page(endpoint):
        """Seiten mit dem Seitengerüst der neuen Oberfläche, die nur zur bisherigen gehören (V10-425)."""
        return endpoint in {"household_page", "neu_card_settlement_page"}

    @app.template_global()
    def classic_nav_url(endpoint):
        args = {}
        if classic_shared_page(endpoint):
            args["oberflaeche"] = "klassisch"
        if endpoint in {"overview_page", "depots_page", "depot_holdings_page", "income_page",
                        "accounts_page", "neu_depot_reconciliation_page"}:
            raw_date = request.args.get("date")
            if raw_date:
                day, error = parse_as_of(raw_date, date.today())
                if not error:
                    args["date"] = day.isoformat()
            step = request.args.get("step")
            if step in dict(STEPS):
                args["step"] = step
            if endpoint in {"depot_holdings_page", "neu_depot_reconciliation_page"} and request.args.get("depot"):
                args["depot"] = request.args["depot"]
        return url_for(endpoint, **args)

    app.jinja_env.globals["classic_shared_page"] = classic_shared_page

    @app.url_defaults
    def retain_classic_surface(endpoint, values):
        if not has_request_context() or request.args.get("oberflaeche") != "klassisch":
            return
        if (classic_shared_page(endpoint) or endpoint.startswith(("neu_onlineabruf_", "neu_market_cache", "neu_rebuild_derived_balances"))
                or endpoint in {"save_tax_subject", "save_tax_institution_setting", "save_loss_pot_opening", "save_base_rate",
                                "save_exemption_order"}):
            values.setdefault("oberflaeche", "klassisch")

    @app.context_processor
    def navigation_counts():
        """V10-47: „n offen“ an „Importe“ aus ImportPage.open_count; V10-71: Buchungsanzahl aus TransactionPage.total_count.

        Ohne Kernwert erscheint kein Zähler statt einer erfundenen 0.
        """
        if request.endpoint in (None, "static", "health", "instrument_logo", "bank_logo"):
            return {}
        counts = {}
        if "open_imports" in g:
            counts["nav_open_imports"] = g.open_imports  # Seite hat die Importliste bereits gelesen
        else:
            try:
                counts["nav_open_imports"] = getattr(import_head(), "open_count", None)
            except (ApplicationError, sqlite3.Error, AttributeError):
                pass
        counts["nav_booking_count"] = booking_count()
        counts["course_server_url"] = course_server_url()
        counts["status_dates"] = status_dates                # erst die Statuszeile von /neu/ liest die Datenbank
        return counts

    def course_server_url() -> str:
        """Startseite des eingerichteten Kursservers für die Statuszeile; leer ohne brauchbare Adresse."""
        value = os.environ.get("PORTMAN_V10_DATASERVER_URL", "").strip() or os.environ.get("PORTMAN_V10_FX_API_URL", "").strip()
        try:
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or "@" in parsed.netloc:
                return ""
        except ValueError:
            return ""
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/').removesuffix('/api/v1')}/"

    def status_dates() -> dict:
        """V10-396: letzter Import und letzte eigene Änderung als Text; ohne lesbaren Wert fehlt der Eintrag."""
        found = {}
        try:
            last_import = workflow.get_last_import_at()
            found["imported"] = datetime.fromisoformat(last_import).strftime("%d.%m.%y, %H:%M") if last_import else "noch keiner"
        except (ApplicationError, sqlite3.Error, AttributeError, TypeError, ValueError):
            pass
        try:
            change = workflow.get_last_change()
            if change:
                found["changed"], found["changed_what"] = f"{change[0]:%d.%m.%y, %H:%M}", change[1]
        except (ApplicationError, sqlite3.Error, AttributeError, TypeError, ValueError):
            pass
        return found

    def booking_count():
        """Gesamtzahl aller Buchungen; nur wenn der Kern total_count liefert (V10-71), sonst keine Abfrage."""
        if not TRANSACTION_COUNT_AVAILABLE:
            return None
        if "booking_count" in g:
            return g.booking_count
        try:
            # Im Rechenstand je Datenstand (20.12.2026: die Zählung kostete jede Seite spürbar Zeit).
            counter = getattr(workflow, "transaction_count", None)
            g.booking_count = (counter() if counter is not None
                               else getattr(workflow.search_transactions(Search(limit=1)), "total_count", None))
        except Exception:  # noqa: BLE001 – ein Navigationszähler darf keine Seite abbrechen; ohne Wert keine Anzeige
            g.booking_count = None
        return g.booking_count

    def recent_imports_summary():
        """Neueste Importe aus der ersten Seite der Importliste (begrenzt, keine Vollhistorie) und Zahl offener Importe."""
        try:
            page = workflow.list_imports(None, RECENT_IMPORT_WINDOW)
        except (ApplicationError, sqlite3.Error):
            return None
        g.open_imports = getattr(page, "open_count", None)  # älterer Kern ohne Zähler: unbekannt, nicht 0
        return {
            "recent": tuple({
                "job_id": item.job_id,
                "started_at": item.started_at.replace("T", " ")[:16],
                "filenames": item.filenames,
                "status_code": item.import_status,
                "status": IMPORT_STATUS_LABELS.get(item.import_status, item.import_status),
            } for item in page.items),
            # V10-47: exakter Kernzähler (started/preview) unabhängig von der gelesenen Seite.
            "open_previews": g.open_imports,
            "last_started": page.items[0].started_at.replace("T", " ")[:16] if page.items else None,
        }

    FOLDER_FILE_LIMIT = 50

    RECENT_IMPORTS = 10

    def folder_view(open_folder=None):
        """V10-130: Ordner mit Zählern aus list_import_folders; aufgeklappte Ordner zeigen die erste Dateiseite."""
        page = workflow.list_import_folders()
        # Erste Dateiseite aller Ordner mit einem Aufruf statt einem je Ordner (30.11.2026).
        first = getattr(workflow, "list_import_folder_first_files", None)
        first_pages = {value.folder: value for value in first(FOLDER_FILE_LIMIT)} if first else None
        folders = []
        for item in page.items:
            key = "" if item.folder is None else item.folder
            if not item.direct_count:
                files = None
            elif first_pages is not None:
                files = first_pages.get(item.folder)
            else:
                files = workflow.list_import_folder_files(item.folder, None, FOLDER_FILE_LIMIT)
            folders.append({
                "key": key, "name": item.name, "path": item.folder or "Ordner unbekannt", "depth": item.depth,
                "files": item.file_count, "direct": item.direct_count, "committed": item.committed, "open": item.open,
                "rolled_back": item.rolled_back, "failed": item.failed,
                "last": (item.last_started_at or "").replace("T", " ")[:16],
                "is_open": open_folder is not None and (key == open_folder or open_folder.startswith(key + "/")),
                "file_rows": tuple({
                    "name": value.name, "started_at": value.started_at.replace("T", " ")[:16],
                    "status": IMPORT_STATUS_LABELS.get(value.import_status, value.import_status), "status_code": value.import_status,
                    "document_status": value.document_status or "", "job_url": url_for("job_page", job_id=value.job_id),
                    "pdf_url": url_for("open_document", document_id=value.document_id),
                } for value in files.items) if files else (),
                "more_url": url_for("import_folder_page", path=key, cursor=files.next_cursor) if files and files.next_cursor else None,
            })
        # Nutzerwunsch 30.12.2026: Unterordner stecken im Elternordner, je Ebene der zuletzt benutzte Ordner zuerst.
        for number, folder in enumerate(sorted(folders, key=lambda value: value["last"], reverse=True), 1):
            folder["number"], folder["children"] = number, []
        by_key = {folder["key"]: folder for folder in folders if folder["key"]}
        roots = []
        for folder in sorted(folders, key=lambda value: value["number"]):
            parent = by_key.get(folder["key"].rpartition("/")[0]) if folder["key"] else None
            (roots if parent is None else parent["children"]).append(folder)
        return tuple(roots)

    def import_rows(items):
        return tuple({
            "import_id": item.import_id,
            "can_roll_back": item.import_status == "committed",
            "can_discard": item.import_status == "preview",
            "job_id": item.job_id,
            "started_at": item.started_at.replace("T", " ")[:19],
            "duration": _duration_text(item.read_seconds),
            "filenames": item.filenames,
            "import_status": IMPORT_STATUS_LABELS.get(item.import_status, item.import_status),
            "import_status_code": item.import_status,
            "job_status": STATUS_LABELS.get(item.job_status, item.job_status),
            "job_status_code": item.job_status,
            "candidates": item.candidate_count,
            "rolled_back": item.import_status == "rolled_back",
            "can_delete": item.import_status in DELETABLE_IMPORT_STATUSES,
            "bank": item.bank,
            "import_label": (f"{len(item.filenames)} Belege" if len(item.filenames) > 1 else item.filenames[0] if item.filenames else "keine Datei"),
            "reason": item.error_code,
        } for item in items)

    REPARSE_STATUS = {"running": "läuft", "completed": "abgeschlossen", "failed": "fehlgeschlagen", "interrupted": "unterbrochen"}

    def reparse_view():
        getter = getattr(workflow, "get_latest_reparse", None)
        run = getter() if getter else None
        lister = getattr(workflow, "list_reparse_documents", None)
        # V10-487: Während eines Laufs zeigt die Seite nur den Fortschritt; die Beleglisten kosten je Aufbau Zeit.
        running = run is not None and run.status == "running"
        documents = tuple(lister()) if lister and not running else ()
        if run is None:
            return {"available": getter is not None, "run": None, "unsupported": unsupported_count(), "documents": documents}
        return {"available": True, "run": {
            "status": REPARSE_STATUS.get(run.status, run.status), "running": run.status == "running",
            "started": run.started_at.replace("T", " ")[:16], "finished": (run.finished_at or "").replace("T", " ")[:16],
            "processed": run.processed, "total": run.document_count, "parser": run.parser_version or "unbekannt",
            "counts": tuple(f"{key}: {value}" for key, value in run.counts if value and not key.startswith("Beleg ")),
            "changed": tuple(key.removeprefix("Beleg ") for key, value in run.counts
                             if value and key.startswith("Beleg ") and not key.endswith(": keine Ergänzung nötig")),
            "percent": run.processed * 100 // run.document_count if run.document_count else 0, "message": run.message},
            "unsupported": unsupported_count(), "documents": documents}

    def unsupported_count():
        counter = getattr(workflow, "count_unsupported_documents", None)
        lister = getattr(workflow, "list_unsupported_documents", None)
        try:
            if counter:
                return counter()
            return len(lister()) if lister else 0
        except ApplicationError:
            return 0

    @app.post("/imports/reparse")
    def start_reparse_route():
        """Legacy-Auswahl: Belege erneut in eine normale, prüfbare Importvorschau laden."""
        try:
            job, skipped = workflow.start_reprocessing_import(tuple(dict.fromkeys(request.form.getlist("document_id"))))
        except ApplicationError as error:
            flash(f"Wiederverarbeitung nicht gestartet: {error.message}")
            return redirect(url_for("imports_page", view="imports", tab="reparse"), code=303)
        if skipped:
            flash(f"{len(skipped)} unveränderte Belege übersprungen.")
        if job is None:
            flash("Keine ausgewählten Belege benötigen eine neue Parserprüfung.")
            return redirect(url_for("imports_page", view="imports", tab="reparse"), code=303)
        return redirect(url_for("job_page", job_id=job.job_id), code=303)

    @app.post("/imports/reparse-all")
    def start_reparse_all_route():
        """V10-487: alle übernommenen Belege im Hintergrund nachauswerten; ergänzt nur fehlende Angaben."""
        try:
            workflow.start_reparse()
        except ApplicationError as error:
            flash(f"Nachauswertung nicht gestartet: {error.message}")
        return redirect(url_for("imports_page", view="imports", tab="reparse"), code=303)

    @app.post("/imports/reprocess-stored")
    def reprocess_stored_documents_route():
        """Gespeicherte Quellen durch den regulären Importparser in eine prüfbare Vorschau geben."""
        return_to_list = lambda: redirect(url_for(
            "imports_page", view="imports", tab="reparse", q=request.form.get("q", ""),
            document_status=request.form.get("document_status", "all"), parser_bank=request.form.get("parser_bank", ""),
            document_type=request.form.get("document_type", ""), parser_version=request.form.get("parser_version", ""),
            document_page=request.form.get("document_page", 1)), code=303)
        try:
            job, skipped = workflow.start_reprocessing_import(tuple(dict.fromkeys(request.form.getlist("document_id"))))
        except ApplicationError as error:
            flash(f"Wiederverarbeitung nicht gestartet: {error.message}")
            return return_to_list()
        if skipped:
            flash(f"{len(skipped)} unveränderte Belege mit gleicher Parser-/API-/Schema-Version übersprungen.")
        if job is None:
            flash("Keine ausgewählten Belege benötigen eine neue Parserprüfung.")
            return return_to_list()
        return redirect(url_for("job_page", job_id=job.job_id), code=303)

    @app.post("/imports/reimport-unsupported")
    def reimport_unsupported_route():
        """Bisher abgelehnte, gespeicherte Belege mit dem aktuellen Parser erneut einlesen (normale Prüfung und Übernahme)."""
        documents = workflow.list_unsupported_documents()
        if not documents:
            flash("Keine bisher abgelehnten Belege vorhanden.")
            return redirect(url_for("imports_page", view="imports", tab="reparse"), code=303)
        try:
            job = workflow.start_import(ImportStart(tuple(item.document_id for item in documents)))
        except ApplicationError as error:
            flash(f"Erneutes Einlesen nicht gestartet: {error.message}")
            return redirect(url_for("imports_page", view="imports", tab="reparse"), code=303)
        return redirect(url_for("job_page", job_id=job.job_id), code=303)

    @app.get("/imports/folder")
    def import_folder_page():
        """V10-130: alle Dateien eines Ordners seitenweise (ohne Unterordner)."""
        path = request.args.get("path", "")
        cursor = request.args.get("cursor") or None
        try:
            page = workflow.list_import_folder_files(path or None, cursor, 100)
        except ApplicationError as error:
            abort(409 if error.code == ErrorCode.STALE_REVISION else 400, description=error.message)
        return render_template(
            "import_folder.html", path=page.folder or "Ordner unbekannt", key=path,
            rows=tuple({
                "name": value.name, "started_at": value.started_at.replace("T", " ")[:16],
                "status": IMPORT_STATUS_LABELS.get(value.import_status, value.import_status), "status_code": value.import_status,
                "document_status": value.document_status or "", "job_url": url_for("job_page", job_id=value.job_id),
                "pdf_url": url_for("open_document", document_id=value.document_id),
            } for value in page.items),
            next_url=url_for("import_folder_page", path=path, cursor=page.next_cursor) if page.next_cursor else None,
            branch=branch, commit=commit, profile=profile)

    @app.get("/imports")
    def imports_page():
        cursor = request.args.get("cursor") or None
        view = "imports" if cursor or request.args.get("view") == "imports" else "folders"
        tab = request.args.get("tab", "pending")
        if tab not in {"pending", "history", "reparse"}:
            tab = "pending"
        context = {"rows": (), "next_cursor": None, "error": None, "is_continuation": cursor is not None,
                   "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
                   "branch": branch, "commit": commit, "profile": profile, "view": view, "folders": (),
                   "tab": tab}
        if view == "folders" and hasattr(workflow, "list_import_folders"):
            try:
                context["folders"] = folder_view(request.args.get("open"))
                page = workflow.search_imports(limit=RECENT_IMPORTS) if hasattr(workflow, "search_imports") else workflow.list_imports(None, RECENT_IMPORTS)
                context["recent"] = import_rows(page.items)
                g.open_imports = getattr(page, "open_count", None)
            except ApplicationError as error:
                context["error"] = error.message
                return render_template("imports.html", **context), 400
            for key in ("discarded", "deleted", "skipped"):
                context[key] = request.args.get(key, type=int)
            context["released"] = request.args.get("released") == "1"
            return render_template("imports.html", **context)
        context.update({
            "query": request.args.get("q", "").strip(), "bank_filter": request.args.get("bank", "").strip(),
            "date_from": request.args.get("from", ""), "date_to": request.args.get("to", ""),
            "status_filter": request.args.get("status", ""),
        })
        if tab == "reparse":
            context["reparse"] = reparse_view()
            document_status = request.args.get("document_status", "all")
            context["document_status"] = document_status if document_status in {"all", "eligible", "unsupported"} else "all"
            docs = context["reparse"]["documents"]
            unsupported_ids = ({item.document_id for item in workflow.list_unsupported_documents()}
                               if docs and hasattr(workflow, "list_unsupported_documents") else set())
            docs = tuple({**item, "status": "unsupported" if item["document_id"] in unsupported_ids else "eligible"} for item in docs)
            if context["document_status"] != "all":
                docs = tuple(item for item in docs if item["status"] == context["document_status"])
            if context["query"]:
                needle = context["query"].casefold()
                docs = tuple(item for item in docs if needle in item["name"].casefold())
            context["reparse"] = {**context["reparse"], "documents": docs}
            running = bool(context["reparse"]["run"] and context["reparse"]["run"]["running"])
            context["reparse_filtered"] = bool(context["query"]) or any(
                request.args.get(key, "") not in ("", "all") for key in ("document_status", "parser_bank", "document_type", "parser_version", "document_page"))
            if hasattr(workflow, "list_reprocessing_documents") and not running:
                filters = {
                    "query": context["query"], "bank": request.args.get("parser_bank", "").strip(),
                    "document_type": request.args.get("document_type", "").strip(),
                    "parser_version": request.args.get("parser_version", "").strip(),
                    "document_status": context["document_status"],
                    "page": request.args.get("document_page", 1, type=int) or 1, "page_size": 100,
                }
                context["reprocessing_filters"] = filters
                context["reprocessing_options"] = workflow.reprocessing_document_options()
                reprocessing_page = workflow.list_reprocessing_documents(**filters)
                context["reprocessing_documents"], context["reprocessing_total"] = reprocessing_page.documents, reprocessing_page.total
                context["reprocessing_page"] = filters["page"]
                context["reprocessing_previous"] = filters["page"] > 1
                context["reprocessing_next"] = filters["page"] * filters["page_size"] < context["reprocessing_total"]
            return render_template("imports.html", **context)
        try:
            tab_status = "pending" if tab == "pending" else (context["status_filter"] or "history")
            page = workflow.search_imports(
                cursor=cursor, limit=50, status=tab_status,
                query=context["query"] if tab == "history" else None,
                bank=context["bank_filter"] if tab == "history" else None,
                date_from=context["date_from"] if tab == "history" else None,
                date_to=context["date_to"] if tab == "history" else None,
            )
            items = page.items
            g.open_imports = getattr(page, "open_count", None)  # älterer Kern ohne Zähler: unbekannt, nicht 0
        except ApplicationError as error:
            context["error"] = "Importliste hat sich geändert; bitte von vorn laden." if error.code == ErrorCode.STALE_REVISION else error.message
            return render_template("imports.html", **context), 409 if error.code == ErrorCode.STALE_REVISION else 400
        context["rows"] = import_rows(items)
        context["next_cursor"] = page.next_cursor
        if page.next_cursor:
            context["next_url"] = url_for("imports_page", view="imports", tab=tab, cursor=page.next_cursor,
                                           q=context["query"] or None, bank=context["bank_filter"] or None,
                                           **{"from": context["date_from"] or None, "to": context["date_to"] or None,
                                              "status": context["status_filter"] or None})
        context["data_revision"] = page.data_revision
        context["discard_available"] = discard_function() is not None
        context["discarded"] = request.args.get("discarded", type=int)
        context["delete_available"] = delete_function() is not None
        context["deleted"] = request.args.get("deleted", type=int)
        context["released"] = request.args.get("released") == "1"
        context["skipped"] = request.args.get("skipped", type=int)
        return render_template("imports.html", **context)

    def with_suggestion(form: InstrumentForm):
        """OpenFIGI-Vorschlag holen und nur leere Felder vorausfüllen; Beleg und Eingabe haben Vorrang."""
        # V10-102: Vorschlag über die Anwendungsmethode; Onlinezugriff nur mit vom Komponierer aktiviertem Client.
        result = workflow.suggest_instrument(isin=form.isin or None, wkn=form.wkn or None)
        suggestion = result.suggestion
        if suggestion:
            form = dataclass_replace(
                form,
                name=form.name.strip() or suggestion.name,
                asset_type=form.asset_type if form.asset_type else (suggestion.asset_type or ""),
            )
        return form, result

    def suggestion_rows():
        """Alle Instrumente mit OpenFIGI-Vorschlag; Zwischenspeicher zuerst, Rest gebündelt abgerufen."""
        instruments = sorted(all_pages(workflow.list_instruments), key=lambda item: (item.name.casefold(), item.instrument_id))
        results = {result.instrument_id: result for result in workflow.list_instrument_suggestions()}
        rows, pending, pending_message = [], 0, None
        for item in instruments:
            result = results.get(item.instrument_id)
            if result is None:
                continue
            identifier = f"ISIN {item.isin}" if item.isin else (f"WKN {item.wkn}" if item.wkn else None)
            suggestion = result.suggestion
            row = {
                "instrument_id": item.instrument_id, "revision": item.revision, "name": item.name,
                "identifier": identifier,
                "logo_url": url_for("instrument_logo", isin=normalize_isin(item.isin)) if normalize_isin(item.isin) else None,
                "type_label": INSTRUMENT_TYPE_LABELS.get(item.asset_type, f"{item.asset_type} (nicht festgelegt)"),
                "suggestion": suggestion, "message": result.message, "changes": False,
            }
            if suggestion:
                current_ids = {(value.identifier_type, value.context, value.value) for value in item.identifiers if value.provider == "openfigi"}
                row["suggested_type_label"] = INSTRUMENT_TYPE_LABELS.get(suggestion.asset_type, "nicht eindeutig")
                row["can_type"] = bool(suggestion.asset_type) and suggestion.asset_type != item.asset_type
                # Art nur vorausgewählt, wenn bisher keine Art aus der Liste festgelegt ist.
                row["default_type"] = row["can_type"] and item.asset_type not in INSTRUMENT_TYPE_LABELS
                row["can_name"] = suggestion.name != item.name
                row["can_ids"] = bool(figi_identifiers(suggestion)) and set(figi_identifiers(suggestion)) != current_ids
                row["changes"] = row["can_type"] or row["can_name"] or row["can_ids"]
            elif identifier and result.message and "kennt" not in result.message:
                pending += 1
                pending_message = result.message
            rows.append(row)
        return rows, pending, pending_message

    def figi_identifiers(suggestion) -> tuple[tuple[str, str, str], ...]:
        context = suggestion.exch_code or "global"
        return tuple((kind, context, value) for kind, value in (("FIGI", suggestion.figi), ("ticker", suggestion.ticker)) if value)

    def render_suggestions(*, error=None, status=200):
        rows, pending, pending_message = suggestion_rows()
        return render_template(
            "instrument_suggestions.html", rows=rows, pending=pending, pending_message=pending_message, error=error,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)), branch=branch, commit=commit, profile=profile,
        ), status

    def render_instruments(*, error=None, saved=None, status=200, form=None, lookup=None, applied=None):
        review_filter = request.args.get("review") == "pending"
        # Reihenfolge Aktien, ETF, Sonstige; innerhalb der Gruppe nach Name (Nutzerwunsch 1. Dezember 2026).
        group = {"stock": 0, "ETF": 1}
        instruments = sorted(all_pages(workflow.list_instruments),
                             key=lambda item: (group.get(item.asset_type, 2), item.name.casefold(), item.instrument_id))
        from portman_v10.web.security_details import details_view
        details = details_view(workflow, instruments)
        if review_filter:
            instruments = [item for item in instruments if item.review_status == "auto_created"]
        factsheets = workflow.get_factsheet_cache(item.isin for item in instruments)
        rows = tuple({
            "instrument_id": item.instrument_id,
            "name": item.name,
            "asset_type": item.asset_type,
            "asset_type_known": item.asset_type in INSTRUMENT_TYPE_LABELS,
            "isin": item.isin or "–",
            "logo_url": url_for("instrument_logo", isin=normalize_isin(item.isin)) if normalize_isin(item.isin) else None,
            "wkn": item.wkn or "–",
            # Liste zeigt von den weiteren Kennungen nur Ticker (Nutzerwunsch 1. Dezember 2026); alle bleiben gespeichert.
            "tickers": tuple(sorted({value.value if value.context.casefold() in ("", "standard") else f"{value.value} ({value.context})"
                                     for value in item.identifiers if value.identifier_type.casefold() == "ticker"})),
            "revision": item.revision,
            "review_status": item.review_status,
            "created_by_import_id": item.created_by_import_id,
            "ter_percent": item.ter_percent.text.replace(".", ",") if item.ter_percent is not None else "",
            "fund": item.asset_type in {"ETF", "fund"},
            "stock": item.asset_type == "stock",  # Aktien haben keine TER: kein Eingabefeld
            "factsheet": factsheets.get(item.isin or ""),
            "details": details["rows"].get(item.instrument_id),
            "partial_exemption": partial_exemption_view(item.instrument_id, date.today())
            if item.asset_type in {"ETF", "fund"} else None,
        } for item in instruments)
        form = form or InstrumentForm()
        # Nur Vorschlag: WKN aus deutscher ISIN („DE000“ + WKN), wenn das Feld leer ist; übernommen erst per Knopf und Speichern.
        derived_wkn = wkn_from_german_isin(form.isin) if form.isin and not form.wkn.strip() else None
        return render_template(
            "instruments.html", rows=rows, details=details, types=tuple(INSTRUMENT_TYPE_LABELS.items()), error=error, saved=saved,
            form=form, lookup=lookup, derived_wkn=derived_wkn, lookup_enabled=workflow.online_lookup_enabled(), applied=applied,
            type_labels=INSTRUMENT_TYPE_LABELS, review_filter=review_filter,
            ter_status=TER_STATUS.get(request.args.get("ter", "")), ter_instrument=request.args.get("ter_id", ""),
            factsheet_status=request.args.get("factsheet", ""), factsheet_instrument=request.args.get("factsheet_id", ""),
            factsheet_batch=request.args.get("factsheet_batch", ""),
            factsheet_updated=request.args.get("factsheet_updated", 0, type=int),
            factsheet_no_data=request.args.get("factsheet_no_data", 0, type=int),
            factsheet_failed=request.args.get("factsheet_failed", 0, type=int),
            factsheet_skipped=request.args.get("factsheet_skipped", 0, type=int),
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)), branch=branch, commit=commit, profile=profile,
        ), status

    def import_label(import_id: str) -> str:
        try:
            job_id = find_job_id(import_id)
            names = [document.name for document in workflow.get_import_document_results(job_id)] if job_id else []
        except ApplicationError:
            names = []
        return ", ".join(names) or f"Import {import_id[:8]}"

    def present_rollback(plan):
        accounts, instruments = {}, {}

        def account_name(account_id):
            if account_id not in accounts:
                try:
                    accounts[account_id] = workflow.get_account(account_id).name
                except ApplicationError:
                    accounts[account_id] = f"Konto {account_id[:8]}"
            return accounts[account_id]

        def instrument_name(instrument_id):
            if instrument_id not in instruments:
                try:
                    instruments[instrument_id] = workflow.get_instrument(instrument_id).name
                except ApplicationError:
                    instruments[instrument_id] = None
            return instruments[instrument_id]

        impacts = []
        for value in plan.balance_impacts:
            # Format laut docs/Schnittstelle.md: Konto-ID|Währung/Instrument|signierter Positionsbetrag
            parts = value.split("|")
            if len(parts) != 3:
                impacts.append({"account": value, "unit": "", "amount": ""})
                continue
            account_id, unit, amount = parts
            kind, _, reference = unit.partition(":")
            if kind == "INSTRUMENT":
                unit = f"{instrument_name(reference) or 'Instrument ' + reference[:8]} (Stück)"
            elif kind == "CURRENCY":
                unit = reference
            impacts.append({"account": account_name(account_id), "unit": unit, "amount": amount})
        return {
            "plan_id": plan.plan_id,
            "revision": plan.revision,
            "imports": tuple(import_label(value) for value in plan.import_ids),
            "import_ids": plan.import_ids,
            "events": len(plan.affected_event_ids),
            "contributions": len(plan.affected_contribution_ids) or len(plan.affected_contributions),
            "documents": len(plan.affected_document_links),
            "impacts": tuple(impacts),
            "removable_instruments": tuple(instrument_name(value) or value for value in plan.removable_instrument_ids),
            "dependencies": plan.unresolved_dependencies,
            "cost_basis_changes": getattr(plan, "cost_basis_changes", ()),
            "warnings": getattr(plan, "warnings", ()),
            "request_id": f"web-rollback-{plan.plan_id}-{plan.revision}",
        }

    def render_imports_error(message: str, status: int):
        return render_template("imports.html", rows=(), next_cursor=None, error=message, is_continuation=False,
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
                               branch=branch, commit=commit, profile=profile), status

    @app.post("/imports/discard")
    def discard_previews():
        """Offene, nicht übernommene Vorschauen verwerfen; Belege und Buchungen bleiben unberührt."""
        if discard_function() is None:
            return render_imports_error("Vorschauen verwerfen ist noch nicht verfügbar: Der Datenkern bietet discard_import noch nicht an.", 501)
        import_ids = tuple(dict.fromkeys(value for value in request.form.getlist("discard_id") if value.strip()))
        if not import_ids:
            return render_imports_error("Bitte mindestens eine offene Vorschau zum Verwerfen auswählen.", 400)
        single = len(import_ids) == 1 and request.form.get("expected_revision")
        try:
            expected = int(request.form["expected_revision"]) if single else None
        except ValueError:
            abort(400, description="Ungültige Vorschauversion")
        done = 0
        for import_id in import_ids:
            try:
                discard_one(import_id, expected)
            except ApplicationError as error:
                prefix = f"Nach {done} verworfenen Vorschauen abgebrochen: " if done else "Vorschau nicht verworfen: "
                message = "Die Vorschau hat sich seit dem Laden der Seite geändert; bitte neu prüfen." if error.code == ErrorCode.STALE_REVISION else error.message
                if single:
                    return render_import_error(import_id, prefix + message, 409 if error.code == ErrorCode.STALE_REVISION else 400)
                return render_imports_error(prefix + message, 409 if error.code == ErrorCode.STALE_REVISION else 400)
            except sqlite3.OperationalError:
                current_app.logger.exception("Vorschau verwerfen: Datenbank belegt")
                prefix = f"Nach {done} verworfenen Vorschauen abgebrochen: " if done else "Vorschau nicht verworfen: "
                message = ("Die Datenbank ist gerade belegt (z. B. durch einen laufenden Import oder eine Rücknahme). "
                           "Bitte kurz warten und erneut verwerfen.")
                if single:
                    return render_import_error(import_id, prefix + message, 503)
                return render_imports_error(prefix + message, 503)
            done += 1
        return redirect(url_for("imports_page", view="imports", discarded=done), code=303)

    @app.post("/imports/delete-open")
    def delete_open_imports_route():
        """Löscht nach Bestätigung alle offenen Vorschauen und fehlgeschlagenen Importe, ohne laufende Jobs anzutasten."""
        if request.form.get("confirm_delete_open") != "1":
            return render_imports_error("Bitte bestätigen, dass alle offenen und fehlgeschlagenen Importe gelöscht werden sollen.", 400)
        if delete_function() is None:
            return render_imports_error("Importe löschen ist noch nicht verfügbar: Der Datenkern bietet delete_imports noch nicht an.", 501)
        try:
            expected = int(request.form.get("expected_data_revision", ""))
            current = workflow.list_imports(None, 1).data_revision
            if expected != current:
                return render_imports_error("Die Importliste wurde geändert; bitte neu laden und die Löschung erneut prüfen.", 409)
            page = workflow.search_imports(cursor=None, limit=500, status="pending")
            pending = list(page.items)
            while page.next_cursor:
                page = workflow.search_imports(cursor=page.next_cursor, limit=500, status="pending")
                pending.extend(page.items)
        except ApplicationError as error:
            return render_imports_error(error.message, 409 if error.code == ErrorCode.STALE_REVISION else 400)

        if any(item.import_status == "started" or item.job_status in {"queued", "running"} for item in pending):
            return render_imports_error("Mindestens ein Import läuft noch. Bitte warten, bis der Lauf beendet ist; es wurde nichts gelöscht.", 409)
        targets = tuple(item for item in pending if item.import_status in {"preview", "failed"})
        if not targets:
            return render_imports_error("Es gibt keine offenen Vorschauen oder fehlgeschlagenen Importe zum Löschen.", 400)
        if any(item.import_status == "preview" for item in targets) and discard_function() is None:
            return render_imports_error("Offene Vorschauen lassen sich mit diesem Datenkern noch nicht löschen.", 501)

        discarded = 0
        try:
            for item in targets:
                if item.import_status == "preview":
                    discard_one(item.import_id)
                    discarded += 1
            expected = workflow.list_imports(None, 1).data_revision
            deleted = delete_function()(
                tuple(item.import_id for item in targets), expected, request_id=secrets.token_hex(16)
            )
        except ApplicationError as error:
            prefix = f"{discarded} offene Vorschau(en) verworfen, " if discarded else ""
            return render_imports_error(f"{prefix}Löschen nicht abgeschlossen: {error.message}",
                                        409 if error.code == ErrorCode.STALE_REVISION else 400)
        except sqlite3.OperationalError:
            current_app.logger.exception("Alle offenen Importe löschen: Datenbank belegt")
            prefix = f"{discarded} offene Vorschau(en) verworfen, " if discarded else ""
            return render_imports_error(prefix + "die Datenbank ist belegt; bitte neu laden und erneut prüfen.", 503)
        return redirect(url_for("imports_page", view="imports", tab="pending", deleted=deleted,
                                deleted_open=1), code=303)

    @app.post("/imports/delete")
    def delete_imports_route():
        """Zurückgenommene, verworfene oder fehlgeschlagene Importe endgültig löschen (über den Anwendungskern)."""
        if delete_function() is None:
            return render_imports_error("Importe löschen ist noch nicht verfügbar: Der Datenkern bietet delete_imports noch nicht an.", 501)
        try:
            expected = int(request.form.get("expected_data_revision", ""))
        except ValueError:
            abort(400, description="Ungültiger Datenstand")
        if request.form.get("all_inactive") == "1":
            if request.form.get("confirm_delete_all") != "1":
                return render_imports_error("Für „alle löschen“ bitte die Bestätigung anhaken.", 400)
            try:
                import_ids = tuple(item.import_id for item in all_pages(workflow.list_imports)
                                   if item.import_status in DELETABLE_IMPORT_STATUSES)
            except ApplicationError as error:
                return render_imports_error(error.message, 409 if error.code == ErrorCode.STALE_REVISION else 400)
            if not import_ids:
                return render_imports_error("Es gibt keine zurückgenommenen, verworfenen oder fehlgeschlagenen Importe zum Löschen.", 400)
        else:
            import_ids = tuple(dict.fromkeys(value for value in request.form.getlist("delete_id") if value.strip()))
            if not import_ids:
                return render_imports_error("Bitte mindestens einen zurückgenommenen, verworfenen oder fehlgeschlagenen Import zum Löschen auswählen.", 400)
        release = request.form.get("release_instrument_origins") == "1"
        if release and request.form.get("confirm_release") != "1":
            return render_imports_error("Bitte bestätigen, dass die Importherkunft der aufgeführten Instrumente gelöst werden soll.", 400)
        preview_delete = getattr(workflow, "preview_delete_imports", None)
        if preview_delete is not None and not release:
            # V10-68: erst lesend prüfen; verbliebene Instrumentherkunft nur nach ausdrücklicher Rückfrage lösen.
            try:
                plan = preview_delete(import_ids)
            except ApplicationError as error:
                return render_imports_error(f"Nichts gelöscht: {error.message}", 409 if error.code == ErrorCode.STALE_REVISION else 400)
            if plan.data_revision != expected:
                return render_imports_error("Der Datenstand hat sich seit dem Laden der Seite geändert; nichts gelöscht. Bitte neu prüfen.", 409)
            if plan.blocking_contributions or plan.instrument_origins:
                return render_delete_confirmation(plan)
        try:
            options = {"request_id": request.form.get("request_id") or None, "release_instrument_origins": True} if release else {}
            deleted = delete_function()(import_ids, expected, **options)
        except ApplicationError as error:
            if error.code == ErrorCode.STALE_REVISION:
                return render_imports_error("Der Datenstand hat sich seit dem Laden der Seite geändert; nichts gelöscht. Bitte neu prüfen.", 409)
            return render_imports_error(f"Nichts gelöscht: {error.message}", 400)
        return redirect(url_for("imports_page", view="imports", deleted=deleted if isinstance(deleted, int) else len(import_ids),
                                released=1 if release else None), code=303)

    def render_delete_confirmation(plan):
        """Rückfrage aus preview_delete_imports: Buchungsbeiträge blockieren, Instrumentherkunft lässt sich lösen."""
        labels = {import_id: import_label(import_id) for import_id in plan.import_ids}
        instruments = {}
        for value in plan.instrument_origins:
            entry = instruments.setdefault(value.target_id, {"instrument_id": value.target_id,
                                                             "name": value.name or f"Instrument {value.target_id[:8]}",
                                                             "reason": value.reason, "imports": []})
            entry["imports"].append(labels.get(value.import_id, value.import_id[:8]))
        return render_template(
            "delete_imports.html", import_ids=plan.import_ids, imports=tuple(labels.values()), data_revision=plan.data_revision,
            blocking_import_ids=tuple(dict.fromkeys(value.import_id for value in plan.blocking_contributions)),
            blockers=tuple({"import": labels.get(value.import_id, value.import_id[:8]), "target": f"{value.target_type} {value.target_id[:8]}",
                            "reason": value.reason} for value in plan.blocking_contributions),
            instruments=tuple(sorted(instruments.values(), key=lambda value: value["name"].casefold())),
            request_id=secrets.token_hex(16), csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch, commit=commit, profile=profile), 409 if plan.blocking_contributions else 200

    @app.post("/rollbacks/preview")
    def preview_rollback_route():
        all_imports = request.form.get("all_imports") == "1"
        import_ids = tuple(dict.fromkeys(value for value in request.form.getlist("import_id") if value.strip()))
        try:
            selection = RollbackSelection(all_imports=True) if all_imports else RollbackSelection(import_ids=import_ids)
        except ValueError:
            return render_imports_error("Bitte mindestens einen übernommenen Import auswählen.", 400)
        try:
            plan = workflow.preview_rollback(selection)
        except ApplicationError as error:
            message = f"Rücknahmevorschau nicht möglich: {error.message}"
            return_to = safe_return_path(request.form.get("return_to", ""))
            if return_to and len(import_ids) == 1:
                return render_import_error(import_ids[0], message, 400)
            return render_imports_error(message, 409 if error.code == ErrorCode.STALE_REVISION else 400)
        return render_template("rollback.html", plan=present_rollback(plan), report=None,
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
                               branch=branch, commit=commit, profile=profile)

    @app.post("/rollbacks/execute")
    def execute_rollback_route():
        try:
            command = ExecuteRollback(request.form.get("plan_id", ""), int(request.form.get("expected_revision", "")), request.form.get("request_id", ""))
        except ValueError:
            return render_imports_error("Ungültige Rücknahmeanfrage.", 400)
        try:
            report = workflow.execute_rollback(command)
        except ApplicationError as error:
            hint = " Bitte die Rücknahmevorschau neu erstellen." if error.code in {ErrorCode.STALE_REVISION, ErrorCode.DEPENDENCY_CONFLICT} else ""
            return render_imports_error(f"Rücknahme nicht ausgeführt: {error.message}.{hint}",
                                        409 if error.code in {ErrorCode.STALE_REVISION, ErrorCode.DEPENDENCY_CONFLICT} else 400)
        return render_template("rollback.html", plan=None, report={
            "imports": tuple(import_label(value) for value in report.removed_import_ids),
            "events": len(report.removed_event_ids),
            "positions": len(report.removed_position_ids),
            "instruments": len(report.removed_instrument_ids),
            "retained": len(report.retained_event_ids),
            "data_revision": report.data_revision,
            "replayed": report.replayed,
        }, csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)), branch=branch, commit=commit, profile=profile)

    @app.get("/instruments")
    def instruments_page():
        saved = None
        if request.args.get("saved"):
            try:
                saved = workflow.get_instrument(request.args["saved"]).name
            except ApplicationError:
                saved = None
        return render_instruments(saved=saved, applied=request.args.get("applied", type=int))

    @app.post("/instruments/suggestions")
    def instrument_suggestions():
        """Nur lesend für die Datenbank: Vorschläge für alle Instrumente holen und zur Prüfung zeigen."""
        if not workflow.online_lookup_enabled():
            return render_instruments(error="Online-Abruf ist abgeschaltet (PORTMAN_V10_ONLINE_LOOKUP=0).", status=409)
        return render_suggestions()

    @app.post("/instruments/suggestions/apply")
    def apply_instrument_suggestions():
        """Angehakte Vorschläge je Instrument über save_instrument mit erwarteter Revision übernehmen."""
        if not workflow.online_lookup_enabled():
            return render_instruments(error="Online-Abruf ist abgeschaltet (PORTMAN_V10_ONLINE_LOOKUP=0).", status=409)
        applied, failures = 0, []
        for instrument_id in dict.fromkeys(request.form.getlist("instrument_id")):
            apply_name = request.form.get(f"apply_name_{instrument_id}") == "1"
            apply_type = request.form.get(f"apply_type_{instrument_id}") == "1"
            apply_ids = request.form.get(f"apply_ids_{instrument_id}") == "1"
            if not (apply_name or apply_type or apply_ids):
                continue
            try:
                expected = int(request.form.get(f"expected_revision_{instrument_id}", ""))
                current = workflow.get_instrument(instrument_id)
            except (ValueError, ApplicationError):
                failures.append(f"{instrument_id[:8]}: nicht gefunden oder ohne gültige Revision")
                continue
            suggestion = workflow.suggest_instrument(instrument_id).suggestion
            if suggestion is None:
                failures.append(f"{current.name}: kein Vorschlag mehr verfügbar")
                continue
            # V10-102: nur ausdrücklich angehakte Felder; Übernahme samt Revision und Kennungsersatz im Kern.
            fields = tuple(name for name, chosen in (
                ("name", apply_name), ("asset_type", apply_type and bool(suggestion.asset_type)),
                ("figi", apply_ids and bool(suggestion.figi)), ("ticker", apply_ids and bool(suggestion.ticker))) if chosen)
            if not fields:
                failures.append(f"{current.name}: gewählte Angaben fehlen im Vorschlag")
                continue
            try:
                workflow.apply_instrument_suggestion(instrument_id, expected, suggestion, fields)
            except ApplicationError as error:
                reason = "inzwischen geändert, bitte Vorschläge neu abrufen" if error.code == ErrorCode.STALE_REVISION else error.message
                failures.append(f"{current.name}: {reason}")
                continue
            except ValueError as error:
                failures.append(f"{current.name}: {error}")
                continue
            applied += 1
        if failures:
            prefix = f"{applied} übernommen. " if applied else ""
            return render_suggestions(error=prefix + "Nicht übernommen: " + "; ".join(failures), status=409)
        return redirect(url_for("instruments_page", applied=applied), code=303)

    @app.get("/instruments/new")
    def new_instrument():
        values = request.args
        form = InstrumentForm(name=values.get("name", ""), isin=values.get("isin", ""), wkn=values.get("wkn", ""),
                              return_to=safe_return_path(values.get("return_to", "")) or "")
        lookup = None
        # Aus der Importvorschau mit Kennung geöffnet: Vorschlag gleich holen (abschaltbar).
        if workflow.online_lookup_enabled() and (form.isin or form.wkn):
            form, lookup = with_suggestion(form)
        return render_instruments(form=form, lookup=lookup)

    @app.post("/instruments/suggest")
    def suggest_instrument():
        """Nur lesend: Maske mit OpenFIGI-Vorschlag erneut anzeigen; gespeichert wird erst mit „Anlegen“."""
        current = None
        instrument_id = request.form.get("instrument_id", "").strip()
        if instrument_id:
            try:
                current = workflow.get_instrument(instrument_id)
            except ApplicationError as error:
                abort(404, description=error.message)
        form = instrument_form_from_request(request.form, current)
        if request.form.get("apply_derived_wkn") == "1":
            # Abgeleitete WKN in die Maske übernehmen, ohne Onlineabruf; gespeichert wird erst mit „Anlegen“/„Speichern“.
            derived = wkn_from_german_isin(form.isin) if form.isin and not form.wkn.strip() else None
            return render_instruments(form=dataclass_replace(form, wkn=derived) if derived else form)
        form, lookup = with_suggestion(form)
        return render_instruments(form=form, lookup=lookup)

    @app.get("/instruments/<instrument_id>/edit")
    def edit_instrument(instrument_id: str):
        try:
            instrument = workflow.get_instrument(instrument_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        return render_instruments(form=form_from_instrument(instrument))

    @app.get("/instruments/<instrument_id>")
    def instrument_detail(instrument_id: str):
        """Wertpapierseite: Stammdaten, Bestand je Depot zum Stichtag (get_overview) und Buchungen (search_transactions)."""
        try:
            instrument = workflow.get_instrument(instrument_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        isin = normalize_isin(instrument.isin)
        as_of, date_error, navigation = as_of_navigation("instrument_detail", "#holdings", instrument_id=instrument_id)
        context = {
            "instrument": {
                "instrument_id": instrument_id, "name": instrument.name, "revision": instrument.revision,
                "type": INSTRUMENT_TYPE_LABELS.get(instrument.asset_type, instrument.asset_type),
                "isin": instrument.isin or "–", "wkn": instrument.wkn or "–",
                "logo_url": url_for("instrument_logo", isin=isin) if isin else None,
                "identifiers": tuple(f"{value.provider}/{value.identifier_type} {value.value} ({value.context})"
                                     for value in instrument.identifiers),
                "review_status": instrument.review_status, "created_by_import_id": instrument.created_by_import_id,
                "ter_percent": instrument.ter_percent.text if getattr(instrument, "ter_percent", None) is not None else None,
                "factsheet": workflow.get_factsheet_cache((instrument.isin,)).get(instrument.isin or ""),
                "fund": instrument.asset_type in {"ETF", "fund"},
            },
            "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            "ter_status": TER_STATUS.get(request.args.get("ter", "")),
            "factsheet_status": request.args.get("factsheet", ""),
            "holdings": {**navigation, "error": date_error, "rows": (), "hidden_zero": 0},
            "history": None,
            "all_bookings_url": url_for("transactions_page", instrument=instrument_id),
            "branch": branch, "commit": commit, "profile": profile,
        }
        context["holdings"]["report_data"] = depot_report_data(as_of, instrument_id=instrument_id)
        accounts = {item.account_id: item for item in all_accounts()}
        try:
            overview = workflow.get_overview(as_of, include_zero=False)
            complete = workflow.get_overview(as_of)
        except ApplicationError as error:
            context["holdings"]["error"] = error.message
        else:
            rows = []
            # V10-103: Nullbestände filtert der Kern; gezählt wird nur, was er für dieses Wertpapier zusätzlich liefert.
            context["holdings"]["hidden_zero"] = (sum(1 for line in complete.lines if line.instrument_id == instrument_id)
                                                  - sum(1 for line in overview.lines if line.instrument_id == instrument_id))
            for line in overview.lines:
                if line.instrument_id != instrument_id:
                    continue
                account = accounts.get(line.account_id)
                rows.append({**line_view(line, "Stück"), "name": account.name if account else f"Konto {line.account_id[:8]}",
                             "active": account.active if account else True,
                             "account_url": url_for("account_detail", account_id=line.account_id, date=as_of.isoformat()) + "#holdings",
                             "transactions_url": url_for("transactions_page", account=line.account_id, instrument=instrument_id)})
            context["holdings"]["rows"] = tuple(sorted(rows, key=lambda value: (not value["active"], value["name"].casefold())))
        context["history"] = balance_history(
            as_of, instrument_id=instrument_id,
            unit_of=lambda point: accounts[point.account_id].name if point.account_id in accounts else f"Konto {point.account_id[:8]}")
        context.update(instrument_activities(instrument_id, accounts))
        context["chart"] = instrument_chart(instrument_id, as_of, accounts)
        context["result"] = instrument_result_panel(instrument_id, as_of, accounts)
        context["position_head"] = instrument_position_head(context["holdings"]["report_data"], context["result"])
        context["income_years"] = instrument_income_years(instrument_id, as_of, context["result"])
        context["partial_exemption"] = partial_exemption_view(instrument_id, as_of) if context["instrument"]["fund"] else None
        context["cost_reports"] = instrument_cost_reports(instrument_id, accounts)
        return render_template("instrument.html", **context)

    COST_CATEGORIES = (("SERVICE", "Dienstleistung"), ("THIRD_PARTY_SERVICE", "Dienstleistung fremd"), ("PRODUCT", "Produkt"),
                       ("FOREIGN_EXCHANGE", "Fremdwährung"), ("TOTAL", "Gesamt"), ("INDUCEMENT", "davon Zuwendungen"))

    def instrument_cost_reports(instrument_id, accounts):
        """V10-181: belegte Kosten je Bankausweis und Jahr aus list_cost_reports; Werte unverändert aus dem Kern."""
        lister = getattr(workflow, "list_cost_reports", None)
        if lister is None:
            return {"rows": (), "columns": COST_CATEGORIES}
        rows = []
        for record in lister(instrument_id=instrument_id):
            depot = accounts.get(record.depot_account_id) if record.depot_account_id else None
            for position in record.positions:
                values = {line.category: line.amount.text for line in position.lines}
                rows.append({
                    "period": (str(record.period_end.year) if (record.period_start.month, record.period_start.day,
                                                               record.period_end.month, record.period_end.day) == (1, 1, 12, 31)
                               and record.period_start.year == record.period_end.year
                               else f"{record.period_start.isoformat()} – {record.period_end.isoformat()}"),
                    "bank": record.bank, "depot": depot.name if depot else (record.depot_reference or "nicht zugeordnet"),
                    "name": position.security_name, "match": position.instrument_match, "currency": record.currency,
                    "amounts": tuple(values.get(key) for key, _label in COST_CATEGORIES),
                    "document_url": url_for("open_document", document_id=record.document_id) if record.document_id else None,
                })
        return {"rows": tuple(rows), "columns": COST_CATEGORIES}

    FUND_TYPE_LABELS = {"equity": "Aktienfonds", "mixed": "Mischfonds", "real_estate": "Immobilienfonds", "other": "sonstiger Fonds"}
    PARTIAL_EXEMPTION_STATUS = {
        "none": "Kein Beleg mit Teilfreistellungssatz – unbekannt.",
        "suggested": "Vorschlag aus Belegen, noch nicht bestätigt; fließt erst nach Bestätigung in Berechnungen ein.",
        "conflict": "Belege widersprechen sich oder nennen keinen gesetzlichen Satz – bitte Belege prüfen.",
        "confirmed": "Bestätigt; passt zu allen Belegen.",
        "contradicted": "Bestätigt, aber ein Beleg nennt einen anderen Satz – bitte prüfen.",
    }
    PARTIAL_EXEMPTION_NOTICE = {"saved": "Teilfreistellungsquote bestätigt.",
                                "changed": "Geänderte Teilfreistellungsquote gespeichert.",
                                "stale": "Nicht bestätigt: Die Daten haben sich geändert; bitte den Vorschlag erneut prüfen.",
                                "invalid": "Ungültige Quote. Bitte einen Prozentwert zwischen 0 und 100 eingeben."}

    def percent_text(value) -> str:
        """Anzeige eines Anteils als Prozent (0.3 → „30 %“); reine Formatierung."""
        return f"{format((Decimal(value.text) * 100).normalize(), 'f')} %".replace(".", ",")

    def partial_exemption_view(instrument_id, as_of):
        """V10-217: Vorschlag/Bestätigung ausschließlich aus suggest_fund_characteristic."""
        getter = getattr(workflow, "suggest_fund_characteristic", None)
        if getter is None:
            return None
        try:
            value = getter(instrument_id, as_of)
        except ApplicationError as error:
            return {"error": error.message}
        return {
            "status": value.status, "status_text": PARTIAL_EXEMPTION_STATUS.get(value.status, value.status),
            "fund_type": FUND_TYPE_LABELS.get(value.fund_type, value.fund_type) if value.fund_type else None,
            "rate": percent_text(value.rate) if value.rate is not None else None,
            "rate_input": format((Decimal(value.rate.text) * 100).normalize(), "f").replace(".", ",")
            if value.rate is not None else "",
            "valid_from": value.valid_from.isoformat() if value.valid_from else None,
            "editable": value.status in {"suggested", "confirmed", "contradicted"} and bool(
                value.rate and value.fund_type and value.valid_from and value.source_document_id),
            "data_revision": value.data_revision, "as_of": as_of.isoformat(),
            "evidence": tuple({"date": item.as_of.isoformat() if item.as_of else "unbekannt", "rate": percent_text(item.rate),
                               "source": "ausgewiesen" if item.source == "stated" else "abgeleitet",
                               "url": url_for("open_document", document_id=item.document_id)} for item in value.evidence),
            "notice": PARTIAL_EXEMPTION_NOTICE.get(request.args.get("tfq", "")),
        }

    @app.post("/instruments/<instrument_id>/partial-exemption")
    def confirm_partial_exemption(instrument_id: str):
        """Bestätigt den aktuellen Vorschlag oder speichert die vom Nutzer geänderte Quote."""
        try:
            expected = int(request.form.get("expected_data_revision", ""))
            as_of = date.fromisoformat(request.form.get("as_of", ""))
        except ValueError:
            abort(400, description="Ungültige Revision oder ungültiges Datum")
        status = "saved"
        try:
            value = workflow.suggest_fund_characteristic(instrument_id, as_of)
            if (value.status not in {"suggested", "confirmed", "contradicted"} or value.rate is None
                    or value.fund_type is None or value.valid_from is None or value.source_document_id is None
                    or value.data_revision != expected):
                status = "stale"
            else:
                rate = value.rate
                fund_type = value.fund_type
                submitted_rate = request.form.get("rate_percent", "").strip()
                if submitted_rate:
                    try:
                        percent = Decimal(submitted_rate.replace(",", "."))
                        if not percent.is_finite() or percent < 0 or percent > 100:
                            raise ValueError("ungültiger Prozentwert")
                    except (ArithmeticError, ValueError):
                        status = "invalid"
                    else:
                        rate = ExactValue(canonical_decimal(percent / Decimal(100)))
                        if rate.text != value.rate.text:
                            status = "changed"
                        fund_type = LEGAL_PARTIAL_EXEMPTION_RATES.get(rate.text, fund_type)
                if status in {"saved", "changed"}:
                    confirmed = value.confirmed
                    workflow.save_fund_characteristic(FundCharacteristicInput(
                        instrument_id, fund_type, rate, value.valid_from, None, value.source_document_id,
                        confirmed.revision if confirmed else None))
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            status = "stale"
        if request.form.get("back") == "list":
            return redirect(url_for("instruments_page", tfq=status, tfq_id=instrument_id), code=303)
        return redirect(url_for("instrument_detail", instrument_id=instrument_id, date=as_of.isoformat(), tfq=status)
                        + "#partial-exemption", code=303)

    ACTIVITY_FILTERS = {"": ("Alle", ()), "buy": ("Käufe", ("BUY",)), "sell": ("Verkäufe", ("SELL", "REDEMPTION")),
                        "income": ("Erträge", ("DIVIDEND", "INTEREST", "DISTRIBUTION", "INCOME")),
                        "cash": ("Kontobuchungen", ("CASH_BOOKING",))}

    def instrument_activities(instrument_id, accounts):
        """V10-177: Aktivitätenliste ausschließlich aus list_instrument_activities; Filter und Seiten im Kern."""
        selected = request.args.get("activity", "")
        if selected not in ACTIVITY_FILTERS:
            selected = ""
        cursor = request.args.get("activity_cursor") or None
        result = {"activities": None, "activities_error": None, "activities_next": None, "activities_total": 0,
                  "activity_filter": selected,
                  "activity_filters": tuple((key, label) for key, (label, _kinds) in ACTIVITY_FILTERS.items())}
        getter = getattr(workflow, "list_instrument_activities", None)
        if getter is None:
            return result
        try:
            items, page = load_full_list(lambda value, size: getter(instrument_id, ACTIVITY_FILTERS[selected][1], value, size),
                                         cursor, 200)
        except ApplicationError as error:
            stale = error.code == ErrorCode.STALE_REVISION
            result["activities_error"] = "Die Vorgänge haben sich geändert; bitte die Seite neu laden." if stale else error.message
            return result

        def name(account_id):
            if not account_id:
                return "–"
            return accounts[account_id].name if account_id in accounts else f"Konto {account_id[:8]}"

        def money(value, currency):
            return {"text": value.text, "currency": currency or "", "tone": amount_tone(value.text)} if value is not None else None

        result["activities_total"] = page.total_count
        result["activities"] = tuple(activity_view(item, name) for item in items)
        if page.next_cursor:
            result["activities_next"] = url_for(request.endpoint, **request.view_args, date=request.args.get("date"),
                                                activity=selected or None, activity_cursor=page.next_cursor) + "#activities"
        return result

    def activity_view(item, account_name, instrument_name=None):
        """Eine Aktivitätenzeile (Wertpapierseite und Depot-Zeitleiste); Werte unverändert aus dem Kern."""
        def money(value, currency):
            return {"text": value.text, "currency": currency or "", "tone": amount_tone(value.text)} if value is not None else None

        instrument_id = getattr(item, "instrument_id", None)
        return {
            "event_id": item.event_id, "date": item.booking_date.isoformat(), "kind": KIND_LABELS.get(item.kind, item.kind),
            "kind_code": item.kind, "depot": account_name(item.depot_account_id), "cash_account": account_name(item.cash_account_id),
            "instrument": instrument_name(instrument_id) if instrument_name and instrument_id else None,
            "instrument_url": url_for("instrument_detail", instrument_id=instrument_id) if instrument_name and instrument_id else None,
            "quantity": item.quantity.text if item.quantity is not None else None,
            "quantity_tone": amount_tone(item.quantity.text) if item.quantity is not None else "",
            "unit_price": _rational_money_view(item.unit_price, item.unit_price_currency or item.currency),
            "unit_price_source": "Belegkurs" if item.unit_price_source == "printed" else "berechnet",
            "amount": money(item.amount, item.currency), "gross": money(item.gross, item.currency),
            # Nutzerauftrag 8. Dezember 2026: ohne Geldposition der gedruckte Zahlungsbetrag, als „laut Beleg“ gekennzeichnet.
            "amount_printed": getattr(item, "amount_source", None) == "printed",
            "fees": item.fees.text if item.fees is not None else None,
            "taxes": item.taxes.text if item.taxes is not None else None,
            "currency": item.currency or "", "documents": item.document_count,
            "completeness": COMPLETENESS_LABELS.get(item.completeness, item.completeness),
            "incomplete": item.completeness != "complete",
        }

    def depot_timeline(account_id, accounts):
        """V10-180: Zeitleiste des Depots aus list_depot_activities; Filter und Seiten im Kern."""
        selected = request.args.get("activity", "")
        if selected not in ACTIVITY_FILTERS:
            selected = ""
        cursor = request.args.get("timeline_cursor") or None
        result = {"rows": None, "error": None, "next": None, "total": 0, "filter": selected,
                  "filters": tuple((key, label) for key, (label, _kinds) in ACTIVITY_FILTERS.items())}
        try:
            items, page = load_full_list(
                lambda value, size: workflow.list_depot_activities(account_id, ACTIVITY_FILTERS[selected][1], value, size),
                cursor, 200)
        except ApplicationError as error:
            stale = error.code == ErrorCode.STALE_REVISION
            result["error"] = "Die Vorgänge haben sich geändert; bitte die Seite neu laden." if stale else error.message
            return result
        instrument_ids = tuple(dict.fromkeys(item.instrument_id for item in items if item.instrument_id))
        instruments = {item.instrument_id: item for item in workflow.get_instruments(instrument_ids)}

        def instrument_name(instrument_id):
            instrument = instruments.get(instrument_id)
            return instrument.name if instrument is not None else f"Instrument {instrument_id[:8]}"

        def account_name(value):
            if not value:
                return "–"
            return accounts[value].name if value in accounts else f"Konto {value[:8]}"

        result["total"] = page.total_count
        result["rows"] = tuple(activity_view(item, account_name, instrument_name) for item in items)
        if page.next_cursor:
            result["next"] = url_for("account_detail", account_id=account_id, date=request.args.get("date"),
                                     activity=selected or None, timeline_cursor=page.next_cursor) + "#timeline"
        return result

    def amount_view(value, currency):
        """Kernbetrag mit Vollständigkeit; unbekannt bleibt unbekannt."""
        if value is None:
            return None
        return {"text": value.amount.text if value.amount is not None else None, "currency": currency,
                "tone": amount_tone(value.amount.text) if value.amount is not None else "",
                "flag": "unvollständig" if value.completeness == "incomplete" else None}

    FEE_LABELS = {"provision": "Provision", "verwahrentgelt": "Verwahrentgelt", None: "Gebühr"}

    def depot_development_view(account_id, as_of):
        """V10-180: Entwicklung je Jahr ausschließlich aus get_depot_development; keine Rechnung in der GUI."""
        result = {"years": (), "error": None, "ter_missing": ()}
        if as_of is None:
            return result
        try:
            development = workflow.get_depot_development(account_id, as_of)
        except ApplicationError as error:
            result["error"] = error.message
            return result
        missing = []
        for year in development.years:
            missing.extend(year.ter_missing_instrument_ids)
        names = {}
        for instrument_id in dict.fromkeys(missing):
            try:
                names[instrument_id] = workflow.get_instrument(instrument_id).name
            except ApplicationError:
                names[instrument_id] = f"Instrument {instrument_id[:8]}"
        latest_missing = development.years[0].ter_missing_instrument_ids if development.years else ()
        result["ter_missing"] = tuple({"name": names[value], "url": url_for("instrument_detail", instrument_id=value) + "#ter"}
                                      for value in latest_missing)
        result["years"] = tuple({
            "year": year.year, "currency": year.currency, "count": year.booking_count,
            "purchases": amount_view(year.purchases, year.currency), "sales": amount_view(year.sales, year.currency),
            "other": amount_view(year.other_cash, year.currency), "cash_flow": amount_view(year.cash_flow, year.currency),
            "income_net": amount_view(year.income_net, year.currency), "income_gross": amount_view(year.income_gross, year.currency),
            "taxes": amount_view(year.taxes, year.currency),
            "fees": tuple({"label": FEE_LABELS.get(fee.subtype, fee.subtype), "amount": amount_view(fee.amount, year.currency)}
                          for fee in year.fees),
            "ter": amount_view(year.ter_estimate, year.currency), "ter_missing": len(year.ter_missing_instrument_ids),
            # V10-181: belegte Kosten laut Kostenausweis ersetzen die TER-Schätzung dieses Jahres (Wert aus dem Kern).
            "reported_costs": ({"text": year.reported_costs.text, "currency": year.currency, "tone": "", "flag": None}
                               if getattr(year, "reported_costs", None) is not None else None),
            "market_value": amount_view(year.market_value_end, year.currency),
            "market_value_as_of": year.market_value_as_of.isoformat() if year.market_value_as_of else None,
            "change": amount_view(year.market_value_change, year.currency),
        } for year in development.years)
        return result

    CHART_WIDTH, CHART_HEIGHT, CHART_PAD = 640, 220, 36
    CHART_MARKER_LIMIT = 200  # neueste Käufe/Verkäufe als Marken; ältere fehlen im Bild, nicht in der Liste

    def instrument_chart(instrument_id, as_of, accounts):
        """V10-178: Marktwert je Depot an Finanzreport-Stichtagen als SVG; Kauf/Verkauf als Marken. Werte nur aus
        get_instrument_report_history; Koordinaten sind reine Darstellung (Float nur für Pixel, nie für Beträge)."""
        result = {"available": hasattr(workflow, "get_instrument_report_history"), "error": None, "depots": (), "price_chart": None}
        if not result["available"] or as_of is None:
            return result
        try:
            history = workflow.get_instrument_report_history(instrument_id, as_of)
        except ApplicationError as error:
            result["error"] = error.message
            return result
        by_depot = {}
        for point in history.points:
            by_depot.setdefault(point.depot_account_id, []).append(point)
        markers_source = []
        trades = None
        if any(len(points) >= 2 for points in by_depot.values()):  # Marken nur, wenn ein Verlauf gezeichnet werden kann
            try:
                trades = workflow.list_instrument_activities(instrument_id, ("BUY", "SELL", "REDEMPTION"), None, CHART_MARKER_LIMIT)
            except (ApplicationError, AttributeError):
                trades = None
        for item in trades.items if trades else ():
            markers_source.append({"date": item.booking_date.isoformat(), "kind_code": item.kind, "kind": KIND_LABELS.get(item.kind, item.kind),
                                   "quantity": item.quantity.text if item.quantity is not None else None,
                                   "depot_account_id": item.depot_account_id})
        depots = []
        for depot_id, points in by_depot.items():
            name = accounts[depot_id].name if depot_id in accounts else f"Depot {depot_id[:8]}"
            rows = tuple({
                "date": point.as_of.isoformat(), "quantity": point.quantity.text if point.quantity is not None else "–",
                "price": _money_view(point.price, point.price_currency), "price_date": point.price_date.isoformat() if point.price_date else None,
                "market_value": _money_view(point.market_value, point.currency),
                "purchase_value": _money_view(point.purchase_value, point.currency),
                "gain_loss": _money_view(point.gain_loss, point.currency, signed=True),
                "return": (f"{(point.report_return * RationalAmount(100)).display(2)} %" if point.report_return is not None else None),
                "return_tone": amount_tone(point.report_return.display(4)) if point.report_return is not None else "",
            } for point in reversed(points))
            plotted = [point for point in points if point.market_value is not None and point.currency]
            currencies = {point.currency for point in plotted}
            svg = None
            if len(plotted) >= 2 and len(currencies) == 1:
                first, last = plotted[0].as_of, plotted[-1].as_of
                span = max((last - first).days, 1)
                values = [float(point.market_value.text) for point in plotted]
                low, high = min(0.0, min(values)), max(values)
                height = (high - low) or 1.0
                inner_w = CHART_WIDTH - 2 * CHART_PAD
                inner_h = CHART_HEIGHT - 2 * CHART_PAD

                def x(day):
                    return round(CHART_PAD + inner_w * (day - first).days / span, 1)

                def y(value):
                    return round(CHART_PAD + inner_h * (1 - (value - low) / height), 1)

                line = " ".join(f"{x(point.as_of)},{y(value)}" for point, value in zip(plotted, values))
                markers = tuple({
                    "x": x(date.fromisoformat(value["date"])), "buy": value["kind_code"] == "BUY",
                    "title": f'{value["date"]} {value["kind"]} {value["quantity"] or ""} Stück',
                } for value in markers_source if value["depot_account_id"] == depot_id and first <= date.fromisoformat(value["date"]) <= last)
                svg = {"width": CHART_WIDTH, "height": CHART_HEIGHT, "line": line, "markers": markers,
                       "dots": tuple({"x": x(point.as_of), "y": y(value), "title": f"{point.as_of.isoformat()}: {point.market_value.text} {point.currency}"}
                                     for point, value in zip(plotted, values)),
                       "baseline": y(low), "top": CHART_PAD, "bottom": CHART_HEIGHT - CHART_PAD,
                       "left": CHART_PAD, "right": CHART_WIDTH - CHART_PAD,
                       "high": f"{plotted[values.index(high)].market_value.text} {plotted[0].currency}",
                       "first": first.isoformat(), "last": last.isoformat(), "currency": plotted[0].currency}
            depots.append({"name": name, "rows": rows, "svg": svg, "latest": rows[0] if rows else None})
        result["depots"] = tuple(sorted(depots, key=lambda value: value["name"].casefold()))
        result["price_chart"] = instrument_price_chart(history.points, accounts)
        return result

    PRICE_SERIES_LIMIT = 6  # Linien je Depot; weitere Depots nur in den Reportständen

    def instrument_price_chart(points, accounts):
        """Kursverlauf je Wertpapier: Kurs laut Finanzreport am Kursdatum (sonst Stichtag), eine Linie je Depot.

        Nur Darstellung der Kernwerte aus get_instrument_report_history: keine Mittelung, kein Zusammenführen
        abweichender Kurse verschiedener Depots. Gleiches Kursdatum mehrfach im selben Depot zählt einmal (erster
        Report). Float nur für Pixel."""
        series = {}
        for point in points:
            if point.price is None or not point.price_currency:
                continue
            day = point.price_date or point.as_of
            values = series.setdefault(point.depot_account_id, {})
            values.setdefault(day, point)
        plotted = {depot: sorted(values.items()) for depot, values in series.items() if values}
        currencies = {point.price_currency for values in plotted.values() for _day, point in values}
        if not plotted or sum(len(values) for values in plotted.values()) < 2:
            return None
        if len(currencies) != 1:
            return {"error": "Kurse in mehreren Währungen – kein gemeinsamer Kursverlauf."}
        currency = next(iter(currencies))
        days = [day for values in plotted.values() for day, _point in values]
        first, last = min(days), max(days)
        span = max((last - first).days, 1)
        prices = [(float(point.price.text), point) for values in plotted.values() for _day, point in values]
        low_value, low_point = min(prices, key=lambda value: value[0])
        high_value, high_point = max(prices, key=lambda value: value[0])
        height = (high_value - low_value) or 1.0
        inner_w, inner_h = CHART_WIDTH - 2 * CHART_PAD, CHART_HEIGHT - 2 * CHART_PAD

        def x(day):
            return round(CHART_PAD + inner_w * (day - first).days / span, 1)

        def y(value):
            return round(CHART_PAD + inner_h * (1 - (value - low_value) / height), 1)

        lines = []
        ordered = sorted(plotted.items(), key=lambda item: (accounts[item[0]].name if item[0] in accounts else item[0]).casefold())
        for index, (depot_id, values) in enumerate(ordered[:PRICE_SERIES_LIMIT]):
            name = accounts[depot_id].name if depot_id in accounts else f"Depot {depot_id[:8]}"
            coordinates = [(x(day), y(float(point.price.text)), day, point) for day, point in values]
            lines.append({
                "name": name, "series": index,
                "line": " ".join(f"{cx},{cy}" for cx, cy, _day, _point in coordinates),
                "dots": tuple({"x": cx, "y": cy, "title": f"{day.isoformat()}: {point.price.text} {currency} ({name})"}
                              for cx, cy, day, point in coordinates),
            })
        latest_day, latest_point = max(((day, point) for values in plotted.values() for day, point in values), key=lambda item: item[0])
        return {"width": CHART_WIDTH, "height": CHART_HEIGHT, "lines": tuple(lines), "currency": currency,
                "top": CHART_PAD, "bottom": CHART_HEIGHT - CHART_PAD, "left": CHART_PAD, "right": CHART_WIDTH - CHART_PAD,
                "first": first.isoformat(), "last": last.isoformat(),
                "high": f"{high_point.price.text} {currency}", "low": f"{low_point.price.text} {currency}",
                "latest": f"{latest_point.price.text} {currency} ({latest_day.isoformat()})",
                "hidden": max(len(ordered) - PRICE_SERIES_LIMIT, 0), "error": None}

    POSITION_HEAD_RESULTS = (("realized_result", "Realisiert"), ("income_net", "Erträge netto"),
                             ("tax", "Steuern"), ("fee", "Gebühren"))

    def instrument_position_head(report_data, result):
        """V10-176: Positionskopf je Depot – nur Kernwerte aus Reportbestand und Kosten/Ergebnis, ohne eigene Rechnung."""
        heads = {}
        for row in report_data.get("rows", ()):
            heads[row["account_id"]] = {
                "name": row["account"], "quantity": row["current"], "fifo_cost": row["fifo_cost"],
                "entry_price": row["entry_price"], "price": row["price"], "price_date": row["price_date"],
                "market_value": row["market_value"], "gain_loss": row["gain_loss"],
                "report_as_of": row["report_as_of"], "results": (),
            }
        for depot in result.get("depots", ()):
            if not depot["depot_account_id"]:
                continue
            head = heads.setdefault(depot["depot_account_id"], {
                "name": depot["name"], "quantity": None, "fifo_cost": None, "entry_price": None, "price": None,
                "price_date": None, "market_value": None, "gain_loss": None, "report_as_of": None, "results": ()})
            results = []
            for category, label in POSITION_HEAD_RESULTS:
                values = tuple(line for code, line in zip(depot["categories"], depot["lines"]) if code == category)
                if values:
                    results.append({"label": label, "values": values})
            head["results"] = tuple(results)
        return tuple(sorted(heads.values(), key=lambda value: value["name"].casefold()))

    INCOME_YEAR_CATEGORIES = ("gross", "net", "tax", "fee")

    def instrument_income_years(instrument_id, as_of, result):
        """V10-176: Erträge je Kalenderjahr und Depot aus get_depot_activity (Kernsummen je Zeitraum); nur Jahre mit Ertrag."""
        getter = getattr(workflow, "get_depot_activity", None)
        history = getattr(workflow, "list_balance_history", None)
        depots = tuple(depot for depot in result.get("depots", ()) if depot["depot_account_id"]
                       and {"income_gross", "income_net"} & set(depot["categories"]))
        if getter is None or history is None or as_of is None or not depots:
            return {"rows": (), "error": None}
        try:
            first = history(instrument_id=instrument_id, date_to=as_of, limit=1).items
            start = first[0].as_of.year if first else as_of.year
            rows = []
            for year in range(as_of.year, start - 1, -1):
                for depot in depots:
                    activity = getter(depot["depot_account_id"], instrument_id, min(as_of, date(year, 12, 31)), date(year, 1, 1))
                    if not any(line.category in {"gross", "net"} for line in activity.lines):
                        continue
                    for currency in sorted({line.currency or "" for line in activity.lines}):
                        cells = {category: tuple({
                            "text": f"{line.amount.text} {line.currency}" if line.amount is not None else "Unbekannt",
                            "subtype": component_label(line.subtype), "complete": line.completeness == "complete",
                        } for line in activity.lines if line.category == category and (line.currency or "") == currency)
                            for category in INCOME_YEAR_CATEGORIES}
                        rows.append({"year": year, "depot": depot["name"], "currency": currency or "Währung unbekannt", **cells})
        except ApplicationError as error:
            return {"rows": (), "error": error.message}
        return {"rows": tuple(rows), "error": None}

    RESULT_LABELS = {
        "acquisition_cost": "Anschaffungskosten", "realized_result": "Realisiertes Ergebnis (Verkäufe)",
        "income_gross": "Erträge brutto", "income_net": "Erträge netto (gutgeschrieben)", "tax": "Steuern",
        "fee": "Gebühren/Provision", "advance_tax": "Vorabpauschale (Steuerinformation)",
        "unclassified_cash": "Weitere Geldbuchungen mit Wertpapierbezug (nicht eingeordnet)",
    }
    RESULT_COMPLETENESS = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}

    def instrument_result_panel(instrument_id, as_of, accounts):
        """V10-125: Kosten und Ergebnis je Depot ausschließlich aus get_instrument_result (keine eigene Finanzlogik)."""
        getter = getattr(workflow, "get_instrument_result", None)
        if getter is None or as_of is None:
            return {"depots": (), "error": None}
        try:
            result = getter(instrument_id, as_of)
        except ApplicationError as error:
            return {"depots": (), "error": error.message}
        return {"error": None, "as_of": as_of.isoformat(), "depots": tuple({
            "depot_account_id": depot.depot_account_id,
            "categories": tuple(line.category for line in depot.lines),
            "name": (accounts[depot.depot_account_id].name if depot.depot_account_id in accounts
                     else f"Depot {depot.depot_account_id[:8]}") if depot.depot_account_id else "Depot offen",
            "lines": tuple({
                "label": RESULT_LABELS.get(line.category, line.category), "subtype": component_label(line.subtype),
                "amount": f"{line.amount.display(2)} {line.currency or ''}".strip() if line.amount is not None else "Unbekannt",
                "tone": amount_tone(line.amount.display(2)) if line.amount is not None else "",
                "count": line.count, "completeness": RESULT_COMPLETENESS.get(line.completeness, line.completeness),
            } for line in depot.lines),
        } for depot in result.depots)}

    @app.post("/instruments/<instrument_id>/factsheet")
    def refresh_instrument_factsheet(instrument_id: str):
        back_to_list = request.form.get("back") == "list"
        review = "pending" if request.form.get("review") == "pending" else None
        def result_url(status):
            if back_to_list:
                return url_for("instruments_page", review=review, factsheet=status, factsheet_id=instrument_id,
                               _anchor=f"instrument-{instrument_id}")
            return url_for("instrument_detail", instrument_id=instrument_id, factsheet=status) + "#factsheet"

        try:
            instrument = workflow.get_instrument(instrument_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        isin = normalize_isin(instrument.isin)
        if not isin:
            return redirect(result_url("no_isin"), code=303)
        try:
            workflow.save_factsheet_cache(workflow.load_factsheet(isin))
        except RuntimeError as error:
            current_app.logger.warning("Factsheet-Abruf für %s fehlgeschlagen: %s", isin, error)
            return redirect(result_url("error"), code=303)
        return redirect(result_url("saved"), code=303)

    @app.post("/instruments/factsheets/refresh")
    def refresh_all_factsheets():
        """Holt und speichert Factsheet-TER und Ausschüttungsart für alle ETF/Fonds mit ISIN."""
        instruments = tuple(item for item in all_pages(workflow.list_instruments)
                            if item.asset_type.casefold() in {"etf", "fund"})
        updated = no_data = failed = skipped = 0
        for instrument in instruments:
            isin = normalize_isin(instrument.isin)
            if not isin:
                skipped += 1
                continue
            value = None
            for attempt in range(2):
                try:
                    value = workflow.load_factsheet(isin)
                    break
                except RuntimeError as error:
                    if attempt == 1:
                        current_app.logger.warning("Factsheet-Abruf für %s fehlgeschlagen: %s", isin, error)
            if value is None:
                failed += 1
                continue
            workflow.save_factsheet_cache(value)
            if value.get("ter_text") or value.get("distribution_text"):
                updated += 1
            else:
                no_data += 1
        return redirect(url_for("instruments_page", review="pending" if request.form.get("review") == "pending" else None,
                                factsheet_batch="done", factsheet_updated=updated, factsheet_no_data=no_data,
                                factsheet_failed=failed, factsheet_skipped=skipped), code=303)

    @app.post("/instruments/<instrument_id>/ter")
    def save_instrument_ter(instrument_id: str):
        """V10-180: TER-Satz über set_instrument_ter; leeres Feld = unbekannt."""
        text = request.form.get("ter_percent", "").strip().replace(",", ".").rstrip("%").strip()
        status = "saved" if text else "cleared"
        try:
            expected = int(request.form.get("expected_revision", ""))
            workflow.set_instrument_ter(instrument_id, ExactValue(text) if text else None, expected)
        except ValueError:
            status = "invalid"
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            status = "stale" if error.code == ErrorCode.STALE_REVISION else "invalid"
        if request.form.get("back") == "list":
            # Spalte „TER“ in der Wertpapierliste: zurück zur Zeile, Filter beibehalten.
            review = "pending" if request.form.get("review") == "pending" else None
            return redirect(url_for("instruments_page", review=review, ter=status, ter_id=instrument_id,
                                    _anchor=f"instrument-{instrument_id}"), code=303)
        return redirect(url_for("instrument_detail", instrument_id=instrument_id, ter=status) + "#ter", code=303)

    @app.post("/instruments/<instrument_id>/confirm-review")
    def confirm_instrument_review(instrument_id: str):
        try:
            expected = int(request.form.get("expected_revision", "-1"))
            workflow.confirm_instrument_review(instrument_id, expected)
        except ValueError:
            abort(400, description="Ungültige Instrumentrevision")
        except ApplicationError as error:
            return render_instruments(error=error.message, status=409)
        return redirect(url_for("instrument_detail", instrument_id=instrument_id), code=303)

    @app.post("/instruments")
    def save_instrument():
        instrument_id = request.form.get("instrument_id", "").strip()
        current = None
        if instrument_id:
            try:
                current = workflow.get_instrument(instrument_id)
            except ApplicationError as error:
                abort(404, description=error.message)
        try:
            value, expected_revision = instrument_input_from_form(request.form, current, workflow)
            saved = workflow.save_instrument(value, expected_revision)
        except (InstrumentFormError, ApplicationError) as error:
            message = error.message if isinstance(error, ApplicationError) else str(error)
            if isinstance(error, ApplicationError) and error.code == ErrorCode.STALE_REVISION:
                message = "Instrument wurde inzwischen geändert; bitte neu öffnen."
            status = 409 if isinstance(error, ApplicationError) and error.code == ErrorCode.STALE_REVISION else 400
            return render_instruments(error=message, status=status, form=instrument_form_from_request(request.form, current))
        return_to = safe_return_path(request.form.get("return_to", ""))
        if return_to:
            return redirect(return_to, code=303)
        return redirect(url_for("instruments_page", saved=saved.instrument_id, _anchor=f"instrument-{saved.instrument_id}"), code=303)

    @app.post("/instruments/<instrument_id>/asset-type")
    def save_instrument_type(instrument_id: str):
        try:
            current = workflow.get_instrument(instrument_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        asset_type = request.form.get("asset_type", "")
        if asset_type not in INSTRUMENT_TYPE_LABELS:
            return render_instruments(error="Bitte eine Art aus der Auswahlliste wählen.", status=400)
        try:
            expected_revision = int(request.form.get("expected_revision", ""))
        except ValueError:
            return render_instruments(error="Erwartete Instrument-Revision fehlt oder ist ungültig.", status=400)
        try:
            # Vollständiger Datensatzstand: Name, ISIN/WKN und alle Kennungen unverändert übernehmen.
            saved = workflow.save_instrument(InstrumentInput(
                current.name, asset_type, current.isin, current.wkn, current.instrument_id, current.identifiers,
            ), expected_revision)
        except ValueError as error:
            return render_instruments(error=str(error), status=400)
        except ApplicationError as error:
            message = "Instrument wurde inzwischen geändert; Liste neu geladen, bitte erneut wählen." if error.code == ErrorCode.STALE_REVISION else error.message
            return render_instruments(error=message, status=409 if error.code == ErrorCode.STALE_REVISION else 400)
        return redirect(url_for("instruments_page", saved=saved.instrument_id, _anchor=f"instrument-{saved.instrument_id}"), code=303)

    def closing_targets(account_id, accounts=None):
        """Nutzerwunsch 7. Dezember 2026: Zielkonten für den Restsaldo beim Deaktivieren eines Geldkontos – andere
        aktive Geldkonten derselben Währung. Die Prüfung selbst macht der Kern."""
        accounts = accounts if accounts is not None else all_accounts()
        source = next((item for item in accounts if item.account_id == account_id), None)
        if source is None or source.kind != "cash":
            return None
        return tuple((item.account_id, f"{item.name} · {item.institution or 'ohne Bank'}") for item in accounts
                     if item.kind == "cash" and item.active and item.account_id != account_id and item.currency == source.currency)

    def accounts_view_args() -> dict:
        """Stichtag und Schritt der Kontenseite (V10-422), damit sie beim Speichern erhalten bleiben; heute = ohne Angabe."""
        as_of, _error = parse_as_of(request.values.get("date"), date.today())
        step = request.values.get("step")
        return {**({"date": as_of.isoformat()} if as_of != date.today() else {}),
                **({"step": step} if step in dict(STEPS) and step != "month" else {})}

    def render_accounts(*, edit_form=None, cash_form=None, depot_form=None, error=None, saved=None, deleted=None,
                        deactivation_prompt=False, closing_date=None, target_account_id=None, prompt_notice=None, open_id=None, status=200):
        accounts = all_accounts()
        rows = account_rows(accounts)
        as_of, date_error = parse_as_of(request.values.get("date"), date.today())
        step = request.values.get("step") if request.values.get("step") in dict(STEPS) else "month"
        balances = institution_view(as_of, step)
        # Je Bankgruppe die Summen des Kerns; mehrere Einträge nur bei unterschiedlicher Schreibweise desselben Namens.
        bank_totals = {}
        for item in balances["institutions"]:
            bank_totals.setdefault(item["group"], []).append(item["totals"])
        new_open = not rows or cash_form is not None or depot_form is not None
        entered_terms = workflow.list_cash_terms()
        exclude = edit_form.account_id if edit_form else None
        banks = sorted({account.institution for account in accounts if account.institution} | {"comdirect"}, key=str.casefold)
        closing_day = closing_date or date.today()
        if isinstance(closing_day, str):
            try:
                closing_day = date.fromisoformat(closing_day)
            except ValueError:
                closing_day = date.today()
        closing_options = closing_targets(edit_form.account_id, accounts) if edit_form and deactivation_prompt else None
        closing_balance = None
        closing_currency = None
        closing_zero = False
        selected_target = None
        if edit_form and deactivation_prompt and edit_form.active and not edit_form.is_cash:
            closing_balance = "kein Geldübertrag (Bestandskonto)"
        elif edit_form and deactivation_prompt and edit_form.active:
            closing_currency = edit_form.currency
            try:
                overview = workflow.get_overview(closing_day, (edit_form.account_id,))
                line = next((value for value in overview.lines if value.account_id == edit_form.account_id
                             and value.instrument_id is None), None)
                closing_balance = line.value.text if line and line.value is not None else "0"
                closing_currency = line.currency if line and line.currency else edit_form.currency
                closing_zero = Decimal(closing_balance) == 0
            except ApplicationError:
                closing_balance = None
            permitted_targets = {value for value, _label in (closing_options or ())}
            selected_target = target_account_id if target_account_id in permitted_targets else None
            if (selected_target is None and closing_balance is not None and not closing_zero
                    and len(permitted_targets) == 1):
                selected_target = next(iter(permitted_targets))
        return render_template(
            "accounts.html",
            rows=rows,
            groups=account_groups(rows),
            balances=balances,
            bank_totals=bank_totals,
            account_balances={account["account_id"]: account for item in balances["institutions"] for account in item["accounts"]},
            as_of=as_of.isoformat(),
            as_of_text=neu_view.german_date(as_of),
            step=step,
            steps=STEPS,
            view_args=accounts_view_args(),
            open_id=open_id,
            new_open=new_open,
            cash_terms={row["account_id"]: cash_terms_view(entered_terms.get(row["account_id"], CashTerms()), date.today())
                        for row in rows if row["is_cash"]},
            dashboard_cash_accounts=workflow.list_dashboard_cash_accounts(),
            cash_types=CASH_FORM_TYPES,
            position_types=POSITION_FORM_TYPES,
            extra_types=EXTRA_IDENTIFIER_TYPES,
            references=reference_options(accounts, exclude),
            banks=banks,
            edit_form=edit_form,
            closing_targets=closing_options if edit_form and deactivation_prompt else closing_targets(edit_form.account_id, accounts) if edit_form else None,
            closing_target_id=selected_target if edit_form and deactivation_prompt and edit_form.active else None,
            closing_balance=closing_balance,
            closing_currency=closing_currency,
            closing_zero=closing_zero,
            closing_date=closing_day.isoformat(),
            deactivation_prompt=deactivation_prompt,
            prompt_notice=prompt_notice,
            today=date.today().isoformat(),
            cash_form=cash_form or AccountForm("checking"),
            depot_form=depot_form or AccountForm("depot", currency=""),
            error=error or date_error or balances["error"],
            saved=saved,
            deleted=deleted,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch,
            commit=commit,
            profile=profile,
        ), status

    INCOME_FLAGS = {"incomplete": ("unvollständig", "Summe der bekannten Einzelwerte; mindestens ein Wert fehlt")}

    def income_amount(value, currency):
        """Kernsumme anzeigen; unbekannt bleibt unbekannt, unvollständig wird markiert."""
        flag, title = INCOME_FLAGS.get(value.completeness, (None, None))
        return {"text": value.amount.text if value.amount is not None else None, "currency": currency,
                "flag": flag, "flag_title": title}

    @app.get("/performance")
    def performance_page():
        """V10-200: Berechnungsbrücke Anfangswert → Endwert; Werte ausschließlich aus get_performance_bridge."""
        today = date.today()
        presets = period_presets(today)
        accounts = sorted(all_accounts(), key=lambda item: (item.kind != "position", not item.active, item.name.casefold()))
        selected = tuple(value for value in request.args.getlist("account") if value)
        error = None
        try:
            date_from = date.fromisoformat(request.args["from"]) if request.args.get("from") else presets[0]["from"]
            date_to = date.fromisoformat(request.args["to"]) if request.args.get("to") else presets[0]["to"]
        except ValueError:
            date_from, date_to, error = presets[0]["from"], presets[0]["to"], "Datum bitte im Format JJJJ-MM-TT angeben."
        context = {
            "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "error": error, "view": None,
            "selected": set(selected),
            "presets": tuple({"label": item["label"], "url": url_for("performance_page", **{"from": item["from"].isoformat(),
                                                                                      "to": item["to"].isoformat(), "account": list(selected)})}
                             for item in presets),
            "account_options": tuple({"id": item.account_id, "name": item.name + ("" if item.active else " (deaktiviert)"),
                                      "kind": "Depot" if item.kind == "position" else "Geldkonto"} for item in accounts),
        }
        depot_ids = [item.account_id for item in accounts if item.kind == "position" and item.active]
        context["selected_depots"] = sum(1 for item in accounts if item.kind == "position" and item.account_id in selected)
        context["all_depots_url"] = url_for("performance_page", **{"from": date_from.isoformat(), "to": date_to.isoformat(),
                                                                   "account": depot_ids}) if depot_ids else None
        context["all_accounts_url"] = url_for("performance_page", **{"from": date_from.isoformat(), "to": date_to.isoformat()})
        if error is None:
            try:
                bridge = workflow.get_performance_bridge(date_from, date_to, selected)
            except ApplicationError as failure:
                context["error"] = failure.message
            else:
                names = {item.account_id: item.name for item in accounts}
                instruments = {key: value[0] for key, value in instrument_names().items()}
                context["view"] = bridge_view(
                    bridge, names, instruments,
                    lambda account_id: url_for("account_detail", account_id=account_id),
                    lambda instrument_id: url_for("instrument_detail", instrument_id=instrument_id),
                    lambda event_id: url_for("transaction_detail", event_id=event_id))
        export_args = {"from": date_from.isoformat(), "to": date_to.isoformat(), "account": list(selected)}
        context["export_csv_url"] = url_for("export_performance", format="csv", **export_args)
        context["export_copy_url"] = url_for("export_performance", **export_args)
        return render_template("performance.html", **context, branch=branch, commit=commit, profile=profile)

    @app.get("/performance/export")
    def export_performance():
        """V10-200: Brücke und Vermögensaufstellung als CSV (``format=csv``, Semikolon, UTF-8 mit BOM) oder Tabulatortext."""
        selected = tuple(value for value in request.args.getlist("account") if value)
        try:
            date_from = date.fromisoformat(request.args.get("from", ""))
            date_to = date.fromisoformat(request.args.get("to", ""))
        except ValueError:
            abort(400, description="Datum bitte im Format JJJJ-MM-TT angeben.")
        try:
            bridge = workflow.get_performance_bridge(date_from, date_to, selected)
        except ApplicationError as failure:
            abort(400, description=failure.message)
        view = bridge_view(bridge, {item.account_id: item.name for item in all_accounts()},
                           {key: value[0] for key, value in instrument_names().items()},
                           lambda _account_id: None, lambda _instrument_id: None, lambda _event_id: None)
        buffer = io.StringIO()
        csv_file = request.args.get("format") == "csv"
        writer = csv.writer(buffer, delimiter=";" if csv_file else "\t", lineterminator="\r\n")
        writer.writerow(BRIDGE_EXPORT_HEADER)
        writer.writerows(bridge_export_rows(view))
        if csv_file:
            name = f"performance_{date_from.isoformat()}_{date_to.isoformat()}.csv"
            return Response("\ufeff" + buffer.getvalue(), mimetype="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"})
        return Response(buffer.getvalue(), mimetype="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})

    @app.get("/payments")
    def payments_page():
        """Reiter „Zahlungen“: Erträge, Gebühren oder Steuern je Zeitraum; Werte nur aus get_payments (Brückenregeln)."""
        today = date.today()
        mode = request.args.get("mode") if request.args.get("mode") in PAYMENT_MODE_LABELS else "earnings"
        granularity = request.args.get("by") if request.args.get("by") in GRANULARITY_LABELS else "year"
        net = mode in INCOME_PAYMENT_MODES and request.args.get("net") == "1"
        cumulative = request.args.get("acc") == "1"
        accounts = sorted(all_accounts(), key=lambda item: (item.kind != "position", not item.active, item.name.casefold()))
        selected = tuple(value for value in request.args.getlist("account") if value)
        default_from = date(today.year - 5, 12, 31)
        error = None
        try:
            date_from = date.fromisoformat(request.args["from"]) if request.args.get("from") else default_from
            date_to = date.fromisoformat(request.args["to"]) if request.args.get("to") else today
            if date_from.year < 1900 or date_to.year > 2200:
                raise ValueError("Zeitraum außerhalb des sinnvollen Bereichs")
        except ValueError:
            date_from, date_to, error = default_from, today, "Datum bitte im Format JJJJ-MM-TT angeben."

        def link(**changes):
            params = {"mode": mode, "by": granularity, "from": date_from.isoformat(), "to": date_to.isoformat(),
                      "account": list(selected), "net": "1" if net else None, "acc": "1" if cumulative else None} | changes
            return url_for("payments_page", **{key: value for key, value in params.items() if value is not None})

        context = {
            "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "mode": mode, "by": granularity,
            "error": error, "view": None, "selected": set(selected), "net": net, "acc": cumulative,
            "income_mode": mode in INCOME_PAYMENT_MODES,
            "net_options": tuple({"label": label, "url": link(net=value), "active": (value == "1") == net}
                                 for label, value in (("brutto", None), ("netto", "1"))),
            "bar_options": tuple({"label": label, "url": link(acc=value), "active": (value == "1") == cumulative}
                                 for label, value in (("je Periode", None), ("kumuliert", "1"))),
            "modes": tuple({"code": code, "label": label, "url": link(mode=code), "active": code == mode}
                           for code, label in PAYMENT_MODE_LABELS.items()),
            "granularities": tuple({"code": code, "label": label, "url": link(by=code), "active": code == granularity}
                                   for code, label in GRANULARITY_LABELS.items()),
            "account_options": tuple({"id": item.account_id, "name": item.name + ("" if item.active else " (deaktiviert)"),
                                      "kind": "Depot" if item.kind == "position" else "Geldkonto"} for item in accounts),
        }
        if error is None:
            try:
                report = workflow.get_payments(date_from, date_to, mode, granularity, selected, net=net)
            except ApplicationError as failure:
                context["error"] = failure.message
            else:
                context["view"] = payments_view(
                    report, {item.account_id: item.name for item in accounts},
                    {key: value[0] for key, value in instrument_names().items()},
                    lambda account_id: url_for("account_detail", account_id=account_id),
                    lambda instrument_id: url_for("instrument_detail", instrument_id=instrument_id),
                    lambda event_id: url_for("transaction_detail", event_id=event_id), cumulative)
        return render_template("payments.html", **context, branch=branch, commit=commit, profile=profile)

    @app.get("/income")
    def income_page():
        """V10-179: Erträge je Jahr, Depot und Wertpapier ausschließlich aus get_income_overview; keine Summen in der GUI."""
        as_of, date_error, navigation = as_of_navigation("income_page", "")
        context = {"as_of": as_of.isoformat() if as_of else "", "nav": navigation, "error": date_error,
                   "years": (), "depots": (), "grand": ()}
        if as_of is None:
            return render_template("income.html", **context)
        try:
            overview = workflow.get_income_overview(as_of)
        except ApplicationError as error:
            context["error"] = error.message
            return render_template("income.html", **context)
        accounts = {item.account_id: item for item in all_accounts()}
        names = {}

        def instrument_name(instrument_id):
            if instrument_id not in names:
                try:
                    names[instrument_id] = workflow.get_instrument(instrument_id).name
                except ApplicationError:
                    names[instrument_id] = f"Instrument {instrument_id[:8]}"
            return names[instrument_id]

        def depot_name(account_id):
            return accounts[account_id].name if account_id in accounts else f"Depot {account_id[:8]}"

        depot_ids = sorted({line.depot_account_id for line in overview.depot_totals},
                           key=lambda value: depot_name(value).casefold())
        context["depots"] = tuple({"name": depot_name(value), "url": url_for("account_detail", account_id=value)}
                                  for value in depot_ids)

        def cells(lines, total):
            by_depot = {line.depot_account_id: line for line in lines}
            return {"currency": total.currency,
                    "total": {"net": income_amount(total.net, total.currency), "gross": income_amount(total.gross, total.currency)},
                    "depots": tuple({"net": income_amount(by_depot[value].net, total.currency),
                                     "gross": income_amount(by_depot[value].gross, total.currency)} if value in by_depot else None
                                    for value in depot_ids)}

        years = []
        for year in sorted({line.year for line in overview.totals}, reverse=True):
            rows = tuple(cells([line for line in overview.depots if line.year == year and line.currency == total.currency], total)
                         for total in overview.totals if total.year == year)
            instruments = tuple(sorted(({
                "depot": depot_name(line.depot_account_id), "instrument": instrument_name(line.instrument_id),
                "url": url_for("instrument_detail", instrument_id=line.instrument_id, date=as_of.isoformat()) + "#income-years",
                "bookings_url": url_for("transactions_page", instrument=line.instrument_id, **{"from": f"{year}-01-01", "to": f"{year}-12-31"}),
                "count": line.booking_count, "net": income_amount(line.net, line.currency), "gross": income_amount(line.gross, line.currency),
            } for line in overview.instruments if line.year == year), key=lambda row: (row["depot"].casefold(), row["instrument"].casefold())))
            years.append({"year": year, "rows": rows, "instruments": instruments})
        context["years"] = tuple(years)
        context["grand"] = tuple(cells(overview.depot_totals, total) for total in overview.grand_totals)
        return render_template("income.html", **context)

    @app.get("/depots")
    def depots_page():
        """V10-88: alle Depots zum Stichtag; Werte ausschließlich aus get_depot_holdings (laut Report) und Stammdaten."""
        as_of, date_error, navigation = as_of_navigation("depots_page", "")
        depots = sorted((item for item in all_accounts() if item.kind == "position"),
                        key=lambda item: (not item.active, item.name.casefold()))
        # Performance 21.11.2026: je Depot ein Kernabruf, den Positionen und Summen gemeinsam nutzen (statt eines
        # zusätzlichen Abrufs über alle Depots); Summen gelten je Abruf, daher nicht über alle Depots zusammen laden.
        rows_by_depot: dict[str, list] = {}
        report_error = None
        for item in depots:
            report = depot_report_data(as_of, (item.account_id,), history=False)
            report_error = report_error or report.get("error")
            rows_by_depot[item.account_id] = [row for row in report["rows"] if row["account_id"] == item.account_id]
        groups = tuple({
            "account": item,
            "url": url_for("account_detail", account_id=item.account_id, date=as_of.isoformat()) + "#holdings",
            "data": {"rows": tuple(rows_by_depot.get(item.account_id, ())), "deviations": ()},
            "positions": len(rows_by_depot.get(item.account_id, ())),
            "totals": depot_totals_view(as_of, item.account_id) if rows_by_depot.get(item.account_id) else (),
        } for item in depots)
        # htmx-Stichtagsblättern: nur den Inhaltsbereich liefern; normale Aufrufe erhalten die ganze Seite.
        template = "_depots_content.html" if htmx_target() == "depots-content" else "depots.html"
        return render_template(template, nav=navigation, as_of=as_of.isoformat(), groups=groups,
                               error=date_error or report_error, branch=branch, commit=commit, profile=profile)

    @app.get("/depot-bestand")
    def depot_holdings_page():
        """Kompakte Stichtagsansicht der ausgewählten Depotbestände."""
        today = date.today()
        as_of, date_error = parse_as_of(request.args.get("date"), today)
        step = request.args.get("step", "month")
        if step not in dict(STEPS):
            step = "month"
        depots = tuple(sorted((item for item in all_accounts() if item.kind == "position"),
                              key=lambda item: (not item.active, item.name.casefold())))
        requested_depot = request.args.get("depot", "")
        depot_ids = {item.account_id for item in depots}
        error = date_error
        if requested_depot and requested_depot not in depot_ids:
            error = error or "Das ausgewählte Depot ist nicht verfügbar."
            requested_depot = ""

        move = request.args.get("move")
        partial = htmx_target() == "depot-holdings-content"
        if move in {"previous", "next", "today"}:
            target = today if move == "today" else shift(as_of, step, -1 if move == "previous" else 1)
            if not partial:
                return redirect(url_for("depot_holdings_page", date=target.isoformat(), step=step,
                                        **({"depot": requested_depot} if requested_depot else {})))
            # htmx-Blättern: ohne Umleitung direkt den Zielstichtag liefern; die Adresszeile erhält die kanonische URL.
            as_of = target

        selected_ids = (requested_depot,) if requested_depot else ()
        # 30.11.2026 (Nutzerwunsch): vollständig ausgebuchte Positionen erscheinen nicht mehr im Bestand, auch wenn der
        # letzte Report sie noch führt; unbekannte Stückzahlen bleiben sichtbar. Die Regel liegt im Kern (Prüfbefund B4).
        report = depot_report_data(as_of, selected_ids, history=False, closed=False)
        error = error or report["error"]
        rows = []
        for row in report["rows"]:
            quantity = row["current"]
            rows.append({
                "depot": row["account"], "wkn": row["wkn"], "ticker": row["ticker"], "isin": row["isin"],
                "name": row["instrument"],
                "instrument_url": url_for("instrument_detail", instrument_id=row["instrument_id"], date=as_of.isoformat()),
                "market_value": row["valuation"]["market_value"] if row.get("valuation") else row["market_value"],
                "entry_price": row["entry_price"],
                "entry_price_source": row["entry_price_source"],
                "entry_basis": row["entry_basis"], "entry_document_url": row["entry_document_url"],
                "document_entry_price": row["document_entry_price"], "entry_price_difference": row["entry_price_difference"],
                "quantity": None if quantity == "Unbekannt" else quantity,
                "gain_loss": row["valuation"]["gain_loss"] if row.get("valuation") else row["gain_loss"],
                "uncovered": row["valuation"]["uncovered"] if row.get("valuation") else None,
            })
        response = make_response(render_template(
            "_depot_holdings_content.html" if partial else "depot_holdings.html", active="depot_holdings_page", nav=(),
            as_of=as_of.isoformat(), step=step, steps=STEPS, depots=depots,
            selected_depot=requested_depot, show_depot=not requested_depot,
            rows=tuple(rows), error=error, branch=branch, commit=commit, profile=profile))
        if partial:
            response.headers["HX-Push-Url"] = url_for("depot_holdings_page", date=as_of.isoformat(), step=step,
                                                      **({"depot": requested_depot} if requested_depot else {}))
        return response

    NEU_PANE_MOVES = 20  # Stückbuchungen je Depot im Detailbereich; alle über „Buchungen“

    def neu_page_args(as_of: date, step: str, depot: str = "", pos: str = "") -> dict:
        """Kanonische Parameter der neuen Bestandsseite (Adresszeile, Links, Lesezeichen)."""
        return {"date": as_of.isoformat(), "step": step, **({"depot": depot} if depot else {}), **({"pos": pos} if pos else {})}

    def neu_holdings_view(as_of: date, step: str, requested_depot: str) -> dict:
        """Positionen und Summen der neuen Bestandsseite aus einem Kernabruf get_depot_holdings(include_history=False,
        include_closed=False); Stammdaten über get_instruments. Nur Formatierung (web/neu.py), keine Finanzregeln.
        Seite und Detailbereich nutzen dieselben Zeilen (Anfragespeicher, kein zweiter Kernabruf)."""
        selected_ids = (requested_depot,) if requested_depot else ()
        report = depot_report_data(as_of, selected_ids, history=False, closed=False)
        totals, data_revision, day_total, held_items = (), None, None, {}
        source_rows = tuple({**row, "accounts": (row["account"],)} for row in report["rows"])
        if not report["error"] and report["available"]:
            holdings = cached_depot_holdings(as_of, selected_ids, False, False)
            data_revision = getattr(holdings, "data_revision", None)
            day_total = day_change_view(holdings.items)
            for item in holdings.items:
                held_items.setdefault(item.instrument_id, []).append(item)
            # Nutzerentscheidung 8. Dezember 2026: berechnete Werte (letzte Abrechnung, aus Buchungen) zählen in den
            # Summen mit und werden gekennzeichnet (Kern: depot_totals_with_calculated).
            with_calculated = getattr(holdings, "totals_with_calculated", None)
            totals = (neu_view.totals_view(with_calculated, _cent_money_view, holdings.returns_with_calculated,
                                           {(metric, currency): count for metric, currency, count in holdings.calculated_counts})
                      if with_calculated is not None else
                      neu_view.totals_view(holdings.totals, _money_view, getattr(holdings, "returns", ())))
            if not requested_depot:
                # Nutzerwunsch 2. Dezember 2026: „Alle Depots“ fasst ein Wertpapier aus mehreren Depots zu einer Zeile
                # zusammen; Summen, Kaufkurs, Kurs und Status kommen aus dem Kern (DepotHoldings.combined).
                source_rows = _combined_holding_rows(source_rows, holdings.combined)
        # Aktien zuerst, danach ETF und Sonstige (Nutzerwunsch 2. Dezember 2026); innerhalb bleibt die Kernreihenfolge.
        masters = _request_memo("instrument_masters", None,
                                lambda: {item.instrument_id: item for item in all_pages(workflow.list_instruments)})

        def holding_group(instrument_id) -> int:
            master = masters.get(instrument_id)
            return 0 if master is not None and master.asset_type == "stock" else 1
        account_ids = {}
        for part in report["rows"]:
            account_ids.setdefault(part["instrument_id"], []).append(part["account_id"])
        rows = []
        for row in source_rows:
            instrument_id = row["instrument_id"]
            depots_of_row = tuple(account_ids.get(instrument_id, ())) or (row["account_id"],)
            # Die Kaufwertspalte bezieht sich auf den angezeigten Bestand. Die Bewertung hat ihren eigenen Stichtag.
            fifo = row.get("fifo_cost") if row["current"] != "Unbekannt" else None
            purchase_value = {**fifo, "text": fifo["text"].removeprefix("≈ ")} if fifo else None
            purchase_source, purchase_report_dates = ("fifo" if fifo else None), ()
            gain_loss, return_ratio, gain_from_bookings = row["gain_loss"], row["return_ratio"], False
            single = len(row["accounts"]) == 1
            market_value, price, price_date = row["market_value"], row["price"], row["price_date"]
            last_trade = (single and market_value is None and price is None and row.get("last_trade_price")
                          and row.get("last_trade_price_date"))
            if last_trade:
                # Nutzerauftrag 8. Dezember 2026: ohne Report letzter bekannter Kurs = Kurs der letzten Abrechnung.
                market_value, price, price_date = (row.get("calculated_market_value"), row["last_trade_price"],
                                                   row["last_trade_price_date"])
            from_report = row["report_as_of"] not in (None, "Kein Report")
            if gain_loss is None and single and row.get("calculated_gain_loss"):
                # Zur Bewertung am Reportstichtag bzw. zum letzten Abrechnungskurs berechnete Wertentwicklung.
                gain_loss, return_ratio = row["calculated_gain_loss"], row["calculated_return_ratio"]
                gain_from_bookings = "report_day" if from_report else "last_trade"
            report_values = None
            if row.get("api_market_value"):
                # Nutzerentscheidung 8. Dezember 2026: neuerer Schlusskurs der Kurs-API bewertet die Position (Kern);
                # die bisherigen Werte (Report bzw. letzte Abrechnung) bleiben im Detailbereich sichtbar.
                report_values = {"market_value": neu_view.money(market_value), "price": neu_view.money(price),
                                 "price_date": (date.fromisoformat(price_date).strftime("%d.%m.%Y") if price and price_date else None),
                                 "by_last_trade": bool(last_trade)}
                market_value, price, price_date = row["api_market_value"], row["api_price"], row["api_price_date"]
                last_trade = False
                if row.get("api_gain_loss"):
                    gain_loss, return_ratio = row["api_gain_loss"], row["api_return_ratio"]
                    gain_from_bookings = "api"
                else:
                    gain_loss = return_ratio = None
                    gain_from_bookings = False
            if (valuation := row.get("valuation")) is not None:
                market_value, price, price_date = valuation["market_value"], valuation["price"], valuation["price_date"]
                last_trade = valuation["source"] == "trade"
                if valuation["source"] == "api" and report_values is None:
                    report_values = {"market_value": neu_view.money(row["market_value"]), "price": neu_view.money(row["price"]),
                                     "price_date": (date.fromisoformat(row["price_date"]).strftime("%d.%m.%Y")
                                                    if row["price_date"] and row["price"] else None),
                                     "by_last_trade": False}
                elif valuation["source"] != "api":
                    report_values = None
                if valuation.get("purchase_source") in {"report", "mixed", "partial"} and valuation.get("purchase_value"):
                    purchase_value = valuation["purchase_value"]
                    purchase_source = valuation["purchase_source"]
                    purchase_report_dates = valuation["purchase_report_dates"]
                gain_loss, return_ratio = valuation["gain_loss"], valuation["return_ratio"]
                gain_from_bookings = ("api" if valuation["source"] == "api" else
                                      "last_trade" if last_trade else "valuation") if gain_loss else False
            rows.append({
                "group": holding_group(instrument_id), "instrument_id": instrument_id,
                "depots": row["accounts"], "name": row["instrument"], "wkn": row["wkn"], "isin": row["isin"],
                "ticker": row["ticker"],
                "instrument_url": url_for("neu_security_page", instrument_id=instrument_id, date=as_of.isoformat()),
                "page_url": url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, instrument_id)),
                "pane_url": url_for("neu_position_detail", instrument=instrument_id, **neu_page_args(as_of, step, requested_depot)),
                "transactions_url": url_for("transactions_page", account=list(depots_of_row), instrument=instrument_id,
                                            to=as_of.isoformat()),
                "logo_url": (url_for("instrument_logo", isin=normalize_isin(row["isin"]))
                             if normalize_isin(row["isin"]) else None),
                "quantity": neu_view.de_number(None if row["current"] == "Unbekannt" else row["current"]),
                "quantity_known": row["current"] != "Unbekannt",
                "quantity_sort": neu_view.sort_value(None if row["current"] == "Unbekannt" else row["current"]),
                "market_value": neu_view.money(market_value), "valued_by_last_trade": bool(last_trade),
                "valued_by_bank_value": bool(valuation and valuation["source"] == "report_value"),
                "purchase_value": neu_view.money(_cent_view(purchase_value)),
                "purchase_source": purchase_source, "purchase_report_dates": purchase_report_dates,
                "uncovered": valuation.get("uncovered") if valuation else None,
                "entry_price": neu_view.money(row["entry_price"]), "entry_price_source": row["entry_price_source"],
                "entry_basis": row["entry_basis"], "entry_document_url": row["entry_document_url"],
                "gain_loss": neu_view.money(gain_loss, signed=True), "gain_from_bookings": gain_from_bookings,
                "gain_loss_percent": neu_view.percent_view(return_ratio),
                "day": day_change_view(held_items.get(instrument_id, ())),
                "pending": pending_purchase_views(held_items.get(instrument_id, ())),
                "price": neu_view.money(price),
                # CSV-Export: Kernwerte unverändert (exakter Dezimaltext, fehlend bleibt None).
                "export": {"quantity": row["current"], "purchase_value": purchase_value, "price": price,
                           "uncovered": valuation.get("uncovered_exact") if valuation else None},
                # Datum des angezeigten Kurses laut Report (DepotHolding.price_date); eine Kurszeit liefert der Kern nicht.
                "price_date": (date.fromisoformat(price_date).strftime("%d.%m.%Y") if price and price_date else None),
                "price_date_sort": price_date if price and price_date else "",
                "price_online_time": row.get("api_online_time") if report_values else None,
                "price_source": row.get("api_source") if report_values else row.get("price_source"),
                "valued_by_api": bool(report_values), "report_values": report_values,
                "api_fx_rate": neu_view.de_number(valuation.get("fx_rate") if valuation is not None else row.get("api_fx_rate"))
                               if report_values else None,
                "api_price_currency": (price or {}).get("currency") if report_values else None,
                "status_code": row["status_code"], "status": row["status"], "report_as_of": row["report_as_of"],
            })
        rows = tuple(sorted(rows, key=lambda row: row["group"]))  # stabil: Reihenfolge je Gruppe bleibt
        return {"rows": rows, "parts": report["rows"], "totals": totals, "error": report["error"], "day": day_total,
                "data_revision": data_revision}

    metric_columns = {"vola": ("Vola", "Volatilität p. a."), "izf": ("IZF", "IZF p. a."), "ttwror": ("TTWROR", "TTWROR")}
    optional_columns = (*map(str, DEVELOPMENT_PERIODS), *metric_columns)

    def chosen_columns() -> tuple[str, ...]:
        """Wählbare Spalten im Depotbestand (Kursentwicklung in Monaten, Volatilität, IZF, TTWROR): Auswahl der Seite, sonst
        die zuletzt auf diesem Gerät gewählte, sonst alle. „0“ blendet alle aus."""
        chosen = request.args.get("spalten") or request.cookies.get("v10_bestandsspalten") or ""
        values = set(chosen.split(","))
        found = tuple(column for column in optional_columns if column in values)
        return found if found or values == {"0"} else optional_columns

    def volatility_view(item) -> dict:
        """Volatilität (V10-435) aus application/volatility; nur Formatierung."""
        if item is None or item.ratio is None:
            return {"key": "vola", "label": "Volatilität", "value": None, "title": f"Unbekannt: {item.reason if item else 'kein Kurs'}"}
        value = {**neu_view.percent_view(item.ratio), "tone": ""}
        skipped = f", {item.skipped} Fehlkurs{'e' if item.skipped > 1 else ''} weggelassen" if item.skipped else ""
        return {"key": "vola", "label": "Volatilität", "value": {**value, "text": value["text"].lstrip("+")},
                "title": f"Schwankung der Tageskurse in Euro vom {item.start:%d.%m.%Y} bis {item.end:%d.%m.%Y}, auf ein Jahr hochgerechnet{skipped}"}

    def return_views(line, waiting: bool) -> dict:
        """IZF und TTWROR (V10-399) aus application/instrument_returns; nur Formatierung. waiting: wird nachgeladen."""
        from portman_v10.web.security_page import PROBLEMS

        def view(key, label, ratio, title, *notes):
            return {"key": key, "label": label, "value": neu_view.percent_view(ratio), "title": title, "waiting": waiting,
                    "notes": tuple(note for note in notes if note)}
        if line is None or line.since is None:
            reason = "wird berechnet" if waiting else f"Unbekannt: {PROBLEMS.get(line.problem, 'nicht bewertbar') if line else 'keine Berechnung'}"
            return {"izf": view("izf", "IZF p. a.", None, reason), "ttwror": view("ttwror", "TTWROR", None, reason)}
        gap = "" if line.complete else f". Davor oder danach nicht berechenbar: {PROBLEMS.get(line.problem, 'Lücke')}"
        period = f"{line.since:%d.%m.%Y} bis {line.until:%d.%m.%Y}, nach Gebühren und Steuern{gap}"
        since = None if line.complete else f"ab {line.since:%m.%Y}"
        until = None if line.current else f"bis {line.until:%m.%Y}"
        annual = neu_view.percent_view(line.ttwror_annual)
        short = "Unter einem Jahr gehalten, daher kein Jahreswert. " if line.irr is None and line.ttwror_annual is None else ""
        return {"izf": view("izf", "IZF p. a.", line.irr, f"{short}{period}", since, until),
                "ttwror": view("ttwror", "TTWROR", line.ttwror, f"Gesamter Zeitraum {period}",
                               f"{annual['text']}\u00a0% p.\u00a0a." if annual else None, since, until)}

    def period_view(months: int) -> dict:
        years = months // 12
        return {"months": months, "label": f"{years}\u00a0J" if years else f"{months}\u00a0M",
                "long": f"{years} {'Jahr' if years == 1 else 'Jahren'}" if years else f"{months} Monaten"}

    def development_view(item, months: int) -> dict:
        """Kursentwicklung (V10-429) aus application/price_development; nur Formatierung."""
        period = period_view(months)
        if item is None or item.ratio is None:
            return {**period, "ratio": None, "title": f"Unbekannt: {item.reason}" if item is not None else "Unbekannt"}
        return {**period, "ratio": neu_view.percent_view(item.ratio),
                "title": f"Kurs in Euro vom {item.end:%d.%m.%Y} gegenüber {item.start:%d.%m.%Y}, ohne Dividenden, unabhängig vom Kaufdatum"}

    def day_change_view(items) -> dict:
        """Gewinn zum Vortag (V10-407) aus application/day_change; nur Formatierung."""
        from portman_v10.application.day_change import day_change
        change = day_change(tuple(items))
        view = {"gain": None, "ratio": neu_view.percent_view(change.ratio), "missing": change.missing, "days": None,
                "title": "Keine zwei aktuellen Kurse aus der Kurs-API"}
        if change.gain is not None:
            view["gain"] = neu_view.money(_cent_rational_view(change.gain, "EUR", signed=True), signed=True)
            view["days"] = (f"{change.last_day:%d.%m.}" if change.first_day == change.last_day
                            else f"{change.first_day:%d.%m.} bis {change.last_day:%d.%m.}")
            view["title"] = (f"Heutige Stückzahl × Kursänderung in Euro: letzter Kurs ({view['days']}) gegenüber "
                             + (f"dem vom {change.previous_day:%d.%m.}" if change.previous_day else "dem Kurs davor"))
        return view

    def neu_position_view(as_of: date, step: str, requested_depot: str, instrument_id: str, view: dict) -> dict | None:
        """Detailbereich einer Position (4. Dezember 2026): dieselbe Zeile wie in der Tabelle, Aufteilung je Depot und
        Herkunft aus depot_report_data, Stückbuchungen nach dem Report über search_transactions, Kursverlauf aus
        get_instrument_report_history. Nur Kernwerte, keine eigene Rechnung; fehlend bleibt „–“."""
        row = next((item for item in view["rows"] if item["instrument_id"] == instrument_id), None)
        if row is None:
            return None
        accounts = {account.account_id: account for account in all_accounts()}
        parts, moves = [], []
        for part in (item for item in view["parts"] if item["instrument_id"] == instrument_id):
            report_day = date.fromisoformat(part["report_as_of"]) if part["report_as_of"][:4].isdigit() else None
            parts.append({
                "name": part["account"], "quantity": neu_view.quantity_text(part["current"]),
                "status_code": part["status_code"], "status": part["status"],
                "market_value": neu_view.money((part.get("valuation") or part)["market_value"]),
                "price": neu_view.money((part.get("valuation") or part)["price"]),
                "report_as_of": report_day.strftime("%d.%m.%Y") if report_day else None,
                "document_url": part["document_url"],
                "entry_price": neu_view.money(part["entry_price"]), "entry_price_source": part["entry_price_source"],
                "entry_basis": part["entry_basis"], "entry_document_url": part["entry_document_url"],
            })
            if report_day is not None and report_day >= as_of:
                continue  # Stand des Reports: keine späteren Bewegungen bis zum Stichtag
            date_from = report_day + timedelta(days=1) if report_day else None
            try:
                page = workflow.search_transactions(Search(account_ids=(part["account_id"],), instrument_ids=(instrument_id,),
                                                           date_from=date_from, date_to=as_of, limit=NEU_PANE_MOVES))
            except (ApplicationError, ValueError):
                continue
            for item in page.items:
                if item.quantity is None or item.quantity_instrument_id not in (None, instrument_id):
                    continue  # nur Stückbuchungen dieses Wertpapiers
                moves.append({"date": item.booking_date, "date_text": item.booking_date.strftime("%d.%m.%Y"),
                              "kind": KIND_LABELS.get(item.kind, item.kind), "depot": part["account"],
                              "quantity": neu_view.de_number(item.quantity.text, signed=True),
                              "url": url_for("transaction_detail", event_id=item.event_id)})
        moves.sort(key=lambda item: item["date"], reverse=True)
        chart = instrument_chart(instrument_id, as_of, accounts).get("price_chart")
        return {"row": row, "parts": tuple(parts), "moves": tuple(moves), "chart": chart,
                "close_url": url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot)),
                "pos": instrument_id}

    def neu_request_state():
        """Stichtag, Schritt und Depot aus der Anfrage (gleiche Regeln für Seite und Detailbereich)."""
        today = date.today()
        as_of, error = parse_as_of(request.args.get("date"), today)
        step = request.args.get("step", "month")
        if step not in dict(STEPS):
            step = "month"
        depots = tuple(sorted((item for item in all_accounts() if item.kind == "position"),
                              key=lambda item: (not item.active, item.name.casefold())))
        requested_depot = request.args.get("depot", "")
        if requested_depot and requested_depot not in {item.account_id for item in depots}:
            error = error or "Das ausgewählte Depot ist nicht verfügbar."
            requested_depot = ""
        return today, as_of, error, step, depots, requested_depot

    @app.get("/neu/onlineabruf")
    def neu_onlineabruf_page():
        job_id = session.get("v10_online_job")
        status, credential_error = None, None
        if job_id:
            try:
                status = workflow.online_status(session.get("v10_online_owner", ""), job_id)
            except OnlineBankingError:
                session.pop("v10_online_job", None)
                job_id = None
        try:
            credentials = workflow.online_credentials_status()
        except OnlineBankingError as error:
            credentials = {"available":False,"windows":False,"providers":{}}
            credential_error = str(error)
        accounts, cursor = [], None
        while True:
            page = workflow.list_accounts(cursor=cursor,limit=100)
            accounts.extend({"id":account.account_id,"name":account.name,"kind":account.kind,"subtype":account.subtype,"currency":account.currency}
                            for account in page.items if account.active)
            cursor = page.next_cursor
            if not cursor:
                break
        try:
            history_plan = workflow.online_history_plan()
        except (OnlineBankingError, ApplicationError):
            history_plan = []
        return render_template("neu/onlineabruf.html", history_plan=history_plan, nav=neu_view.NEU_NAV, active="neu_onlineabruf_page",
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)), error=request.args.get("error"),
            credential_status=credentials["providers"], credential_store_available=credentials["available"], credential_windows=credentials["windows"],
            credential_error=credential_error, credentials_deleted=request.args.get("credentials_deleted") == "1",
            today=date.today().isoformat(), month_start=date.today().replace(day=1).isoformat(),job_id=job_id,
            target_accounts=accounts,initial_status=status,selected_provider=session.get("v10_online_provider", "ing"),
            branch=branch,commit=commit,profile=profile)

    @app.get("/neu/imports")
    def neu_imports_page():
        return redirect(url_for("imports_page", view="imports", tab="reparse", q=request.args.get("q", ""),
                                document_status=request.args.get("document_status", "all")), code=303)

    @app.post("/neu/imports/reprocess")
    def neu_imports_reprocess():
        return_to_list = lambda **extra: redirect(url_for(
            "neu_imports_page", q=request.form.get("q", ""), bank=request.form.get("bank", ""),
            document_type=request.form.get("document_type", ""), parser_version=request.form.get("parser_version", ""),
            document_status=request.form.get("document_status", "all"), page=request.form.get("page", 1), **extra), code=303)
        try:
            job, skipped = workflow.start_reprocessing_import(tuple(dict.fromkeys(request.form.getlist("document_id"))))
        except ApplicationError as error:
            return return_to_list(error=error.message)
        if job is None:
            return return_to_list(notice="Keine neuen Parseränderungen; unveränderte Belege wurden übersprungen.",
                                  skipped=len(skipped))
        return redirect(url_for("job_page", job_id=job.job_id), code=303)

    @app.post("/neu/onlineabruf")
    def neu_onlineabruf_start():
        owner = session.setdefault("v10_online_owner", secrets.token_urlsafe(24))
        try:
            values = {key:request.form.get(key,"") for key in ("provider","fints_username","fints_pin","product_id","tan_medium",
                "comdirect_username","comdirect_pin","client_id","client_secret","history_auto","history_start","history_end","remember_credentials","fetch_documents")}
            if values["provider"] in (*PROVIDERS, "all"):
                session["v10_online_provider"] = values["provider"]
            job_id = workflow.start_online_fetch(owner,values)
        except OnlineBankingError as error:
            return redirect(url_for("neu_onlineabruf_page",error=str(error)),code=303)
        session["v10_online_job"] = job_id
        return redirect(url_for("neu_onlineabruf_page"),code=303)

    @app.post("/neu/onlineabruf/credentials/metadata")
    def neu_onlineabruf_credential_metadata():
        try:
            provider = request.form.get("provider", "")
            if provider not in PROVIDERS:
                raise OnlineBankingError("Bitte eine einzelne Bank auswählen.")
            return jsonify(workflow.online_credential_metadata(provider))
        except OnlineBankingError as error:
            return jsonify(error=str(error)), 400

    @app.post("/neu/onlineabruf/credentials/save")
    def neu_onlineabruf_save_credentials():
        try:
            provider = request.form.get("provider", "")
            if provider not in PROVIDERS:
                raise OnlineBankingError("Bitte eine einzelne Bank auswählen.")
            session["v10_online_provider"] = provider
            return jsonify(workflow.save_online_credentials(provider, request.form.to_dict()))
        except OnlineBankingError as error:
            return jsonify(error=str(error)), 400

    @app.post("/neu/onlineabruf/credentials/delete")
    def neu_onlineabruf_delete_credentials():
        try:
            provider = request.form.get("credential_provider", "")
            workflow.delete_online_credentials(provider)
            session["v10_online_provider"] = provider
        except OnlineBankingError as error:
            if request.form.get("json") == "1":
                return jsonify(error=str(error)), 400
            return redirect(url_for("neu_onlineabruf_page",error=str(error)),code=303)
        if request.form.get("json") == "1":
            return jsonify(stored=False)
        return redirect(url_for("neu_onlineabruf_page",credentials_deleted="1"),code=303)

    @app.post("/neu/onlineabruf/credentials/migrate")
    def neu_onlineabruf_migrate_credentials():
        try:
            directory = request.form.get("legacy_directory","").strip() if request.form.get("legacy_source")=="v09" else None
            if request.form.get("legacy_source")=="v09" and not directory:
                raise OnlineBankingError("Bitte das V09-Banking-Verzeichnis angeben.")
            workflow.migrate_online_credentials(directory)
        except OnlineBankingError as error:
            return redirect(url_for("neu_onlineabruf_page",error=str(error)),code=303)
        return redirect(url_for("neu_onlineabruf_page"),code=303)

    @app.post("/neu/onlineabruf/credentials/reveal")
    def neu_onlineabruf_reveal_credentials():
        try:
            provider = request.form.get("provider","")
            if provider not in PROVIDERS:
                raise OnlineBankingError("Diese Bank wird nicht unterstützt.")
            values = workflow.reveal_online_credentials(provider)
            if not values:
                return jsonify({"error":"Keine Zugangsdaten gespeichert."}),404
            return jsonify(values)
        except OnlineBankingError as error:
            return jsonify({"error":str(error)}),400

    @app.get("/neu/onlineabruf/status")
    def neu_onlineabruf_status():
        try:
            return jsonify(workflow.online_status(session.get("v10_online_owner",""),session.get("v10_online_job",""),
                page=request.args.get("page",1,type=int),query=request.args.get("q","")))
        except OnlineBankingError:
            return jsonify({"state":"expired","error":"Der Abruf ist abgelaufen. Bitte erneut starten."}),404

    @app.post("/neu/onlineabruf/tan")
    def neu_onlineabruf_tan():
        try:
            workflow.submit_online_tan(session.get("v10_online_owner",""),session.get("v10_online_job",""),request.form.get("tan",""))
        except OnlineBankingError as error:
            return redirect(url_for("neu_onlineabruf_page",error=str(error)),code=303)
        return redirect(url_for("neu_onlineabruf_page"),code=303)

    @app.post("/neu/onlineabruf/abbrechen")
    def neu_onlineabruf_cancel():
        try:
            workflow.cancel_online_fetch(session.get("v10_online_owner",""),session.get("v10_online_job",""))
        except OnlineBankingError:
            pass
        return redirect(url_for("neu_onlineabruf_page"),code=303)

    @app.get("/neu/onlineabruf/dokument/<document_id>")
    def neu_onlineabruf_document(document_id):
        try:
            title,content = workflow.get_online_document(session.get("v10_online_owner",""),session.get("v10_online_job",""),document_id)
            return send_file(BytesIO(content),mimetype="application/pdf",as_attachment=True,download_name=title+".pdf")
        except OnlineBankingError:
            abort(404)

    @app.post("/neu/onlineabruf/assignments/save")
    def neu_onlineabruf_save_assignments():
        try:
            assignments = {key.removeprefix("account_"): value for key, value in request.form.items()
                           if key.startswith("account_")}
            workflow.save_online_assignments(session.get("v10_online_owner", ""), session.get("v10_online_job", ""), assignments)
            return jsonify(saved=True)
        except (OnlineBankingError, ApplicationError, ValueError) as error:
            return jsonify(error=str(error)), 400

    @app.post("/neu/onlineabruf/import")
    def neu_onlineabruf_import():
        try:
            assignments = {key.removeprefix("account_"):value for key,value in request.form.items() if key.startswith("account_")}
            job = workflow.start_online_import(session.get("v10_online_owner",""),session.get("v10_online_job",""),assignments,
                include_documents=request.form.get("include_documents")=="1")
            job, message = workflow.automatically_commit_online_import(job)
            flash(message)
            for warning in workflow.confirm_online_balances(session.get("v10_online_owner",""),session.get("v10_online_job","")):
                flash(warning, "error")
            if any(not target for target in assignments.values()):
                flash("Bankquellen ohne Zuordnung wurden übersprungen. Für ihre Übernahme bitte beim nächsten Abruf ein Zielkonto auswählen.")
        except (OnlineBankingError,ApplicationError,ValueError) as error:
            return redirect(url_for("neu_onlineabruf_page",error=str(error)),code=303)
        return redirect(url_for("job_page",job_id=job.job_id),code=303)

    @app.get("/neu/bestand")
    def neu_depot_holdings_page():
        """Neue Oberfläche (1. Dezember 2026, parallel zur bisherigen): Depotbestand zum Stichtag im Anwendungsrahmen
        (4. Dezember 2026) mit Detailbereich (?pos=<instrument_id>). Ohne JavaScript normale Seitenaufrufe."""
        today, as_of, error, step, depots, requested_depot = neu_request_state()
        move = request.args.get("move")
        partial = htmx_target() == "holdings-view"
        pos = request.args.get("pos", "")
        if move in {"previous", "next", "today"}:
            target = today if move == "today" else shift(as_of, step, -1 if move == "previous" else 1)
            if not partial:
                return redirect(url_for("neu_depot_holdings_page", **neu_page_args(target, step, requested_depot, pos)))
            as_of = target  # htmx: direkt den Zielstichtag liefern, die Adresszeile erhält die kanonische URL
        view = neu_holdings_view(as_of, step, requested_depot)
        error = error or view["error"]
        detail = neu_position_view(as_of, step, requested_depot, pos, view) if pos else None
        if detail is None:
            pos = ""  # Position am Stichtag nicht im Bestand: Detailbereich bleibt zu
        columns = chosen_columns()
        periods, metrics = tuple(months for months in DEVELOPMENT_PERIODS if str(months) in columns), tuple(key for key in metric_columns if key in columns)
        ids, developments, volatilities, returns, waiting = tuple(row["instrument_id"] for row in view["rows"]), {}, {}, {}, False
        try:
            developments = workflow.get_price_developments(as_of, periods, ids)
            if "vola" in metrics:
                volatilities = workflow.get_volatilities(as_of, ids)
            if ids and {"izf", "ttwror"} & set(metrics):
                # Noch nicht berechnet: Die Seite erscheint sofort, die Tabelle lädt sich mit kennzahlen=1 nach.
                found = workflow.get_instrument_returns(as_of, (requested_depot,) if requested_depot else (), "EUR",
                                                        only_ready=request.args.get("kennzahlen") != "1")
                waiting = found is None
                returns = {key: line for line in found.lines for key in line.instrument_ids} if found is not None else {}
        except ApplicationError as failure:
            error = error or failure.message

        def metric_views(instrument_id):
            views = {"vola": volatility_view(volatilities.get(instrument_id)), **return_views(returns.get(instrument_id), waiting)}
            return tuple(views[key] for key in metrics)
        rows = tuple({**row, "developments": tuple(development_view(developments.get(row["instrument_id"], {}).get(months), months)
                                                         for months in periods), "metrics": metric_views(row["instrument_id"])} for row in view["rows"])
        selected = next((item for item in depots if item.account_id == requested_depot), None)
        depot_arg = {"depot": requested_depot} if requested_depot else {}
        response = make_response(render_template(
            "neu/_bestand_inhalt.html" if partial else "neu/bestand.html",
            as_of=as_of, as_of_text=neu_view.german_date(as_of), as_of_input=as_of.strftime("%d.%m.%Y"),
            is_today=as_of == today, step=step, steps=STEPS,
            depots=depots, selected_depot=requested_depot, selected=selected, rows=rows, totals=view["totals"], day_total=view["day"],
            depot_count=len({depot for row in rows for depot in row["depots"]}), error=error,
            detail=detail, pos=pos, data_revision=view["data_revision"], periods=tuple(map(period_view, periods)),
            metric_columns=tuple((key, *metric_columns[key]) for key in metrics),
            metrics_url=url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, pos), kennzahlen="1") if waiting else None,
            column_links=tuple({**({"label": metric_columns[column][0], "long": metric_columns[column][1]} if column in metric_columns else
                                   {"label": period_view(int(column))["label"], "long": f"Kurs gegenüber dem vor {period_view(int(column))['long']}"}),
                                "shown": column in columns, "url": url_for(
                "neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, pos),
                spalten=",".join(value for value in optional_columns if (value in columns) != (value == column)) or "0")}
                for column in optional_columns),
            export_url=url_for("neu_depot_holdings_export", **neu_page_args(as_of, step, requested_depot)),
            classic_url=url_for("depot_holdings_page", date=as_of.isoformat(), step=step, **depot_arg),
            nav=neu_view.NEU_NAV, active="neu_depot_holdings_page",
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            prices_url=url_for("neu_fetch_api_prices"), step_value=step,
            branch=branch, commit=commit, profile=profile))
        if partial:
            response.headers["HX-Push-Url"] = url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, pos))
        if "spalten" in request.args:
            # Reine Anzeigeauswahl je Gerät, wie der Schalter X-Ray.
            response.set_cookie("v10_bestandsspalten", ",".join(columns) or "0", max_age=365 * 86400, httponly=True, samesite="Lax", secure=request.is_secure)
        return response

    @app.get("/neu/abgleich")
    def neu_depot_reconciliation_page():
        """Reportstände gegen den Bestand aus Vorreport plus Buchungen prüfen; ausschließlich Kernwerte anzeigen."""
        today, as_of, error, _step, depots, requested_depot = neu_request_state()
        selected_ids = (requested_depot,) if requested_depot else ()
        rows, revision, next_page = (), None, None
        summary = {"reports": 0, "deviations": 0, "open": 0}
        # Seitenweise (20.12.2026): rund 3.400 Reportpositionen ergaben fast 3 MB HTML; die Seite liefert je Aufruf
        # RECONCILIATION_PAGE_SIZE Zeilen, der Rest lädt beim Scrollen nach (base.html, data-more-for).
        status_filter = request.args.get("status", "")
        status_filter = status_filter if status_filter in RECONCILIATION_STATES else ""
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        if not error:
            try:
                holdings = workflow.get_depot_holdings(as_of, selected_ids, include_history=True, include_closed=True,
                                                       include_costs=False, include_evidence=True)
                revision = holdings.data_revision
                accounts = {item.account_id: item.name for item in depots}
                history = tuple(holdings.report_history)
                instrument_ids = tuple(dict.fromkeys(item.instrument_id for item in history))
                instruments = {item.instrument_id: item.name for item in workflow.get_instruments(instrument_ids)} if instrument_ids else {}
                def quantity_sort(value):
                    if value is None:
                        return ""
                    if hasattr(value, "numerator") and hasattr(value, "denominator"):
                        return f"{value.numerator}/{value.denominator}"
                    return getattr(value, "text", str(value))

                def state_of(item):
                    difference = item.difference
                    if difference is not None and difference.numerator == 0:
                        return "Abgeglichen", None
                    if difference is not None:
                        return "Abweichung", None
                    if item.booking_count and item.booked_quantity is None:
                        return "Offen", "Mindestens eine Bewegung hat keine bekannte Stückzahl."
                    if item.previous_report_as_of is None:
                        return "Offen", "Die verfügbaren Buchungen belegen die Reportmenge nicht eindeutig."
                    return "Offen", "Reportmenge ist nicht eindeutig."

                states = [state_of(item)[0] for item in history]
                summary = {"reports": len(history), "deviations": states.count("Abweichung"), "open": states.count("Offen")}
                ordered = sorted(((item, state) for item, state in zip(history, states)
                                  if not status_filter or state == RECONCILIATION_STATES[status_filter]),
                                 key=lambda pair: (pair[0].report_as_of, accounts.get(pair[0].account_id, "Depot unbekannt").casefold(),
                                                   instruments.get(pair[0].instrument_id, "Wertpapier unbekannt").casefold()),
                                 reverse=True)
                start = (page - 1) * RECONCILIATION_PAGE_SIZE
                if start + RECONCILIATION_PAGE_SIZE < len(ordered):
                    next_page = page + 1
                display = []
                for item, _state in ordered[start:start + RECONCILIATION_PAGE_SIZE]:
                    difference = item.difference
                    state, reason = state_of(item)
                    display.append({
                        "report_id": item.report_id, "account": accounts.get(item.account_id, "Depot unbekannt"),
                        "account_id": item.account_id, "instrument": instruments.get(item.instrument_id, "Wertpapier unbekannt"),
                        "instrument_id": item.instrument_id, "report_as_of": item.report_as_of.isoformat(),
                        "reported": _quantity_text(item.reported_quantity), "expected": _quantity_text(item.expected_quantity),
                        "difference": _quantity_text(difference), "state": state, "reason": reason,
                        "reported_sort": quantity_sort(item.reported_quantity), "expected_sort": quantity_sort(item.expected_quantity),
                        "difference_sort": quantity_sort(difference),
                        "previous_as_of": item.previous_report_as_of.isoformat() if item.previous_report_as_of else None,
                        "previous": _quantity_text(item.previous_reported_quantity), "booked": _quantity_text(item.booked_quantity),
                        "booked_sort": quantity_sort(item.booked_quantity),
                        "booking_count": item.booking_count,
                        "document_url": url_for("open_document", document_id=item.source_document_id) if item.source_document_id else None,
                        "transactions_url": url_for("transactions_page", account=item.account_id, instrument=item.instrument_id,
                                                     to=item.report_as_of.isoformat(), **({"from": (item.previous_report_as_of + timedelta(days=1)).isoformat()}
                                                      if item.previous_report_as_of else {})),
                        "bookings": tuple({"date": booking.effective_date.isoformat(),
                                           "kind": KIND_LABELS.get(booking.kind, booking.kind),
                                           "quantity": _quantity_text(booking.quantity),
                                           "url": url_for("transaction_detail", event_id=booking.event_id)}
                                          for booking in item.bookings),
                    })
                rows = tuple(display)
            except ApplicationError as failure:
                error = failure.message
        return render_template("neu/depot_abgleich.html", nav=neu_view.NEU_NAV, active="neu_depot_reconciliation_page",
            as_of=as_of, as_of_text=neu_view.german_date(as_of), depots=depots, selected_depot=requested_depot,
            rows=rows, revision=revision, summary=summary, error=error, notice=request.args.get("notice"),
            status_filter=status_filter, page=page, next_page=next_page,
            rebuild_report=request.args.get("rebuild_report", ""), csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch, commit=commit, profile=profile)

    @app.post("/neu/abgleich/neu-berechnen")
    def neu_rebuild_derived_balances():
        as_of = request.form.get("as_of", "")
        depot = request.form.get("depot", "")
        try:
            expected_revision = int(request.form.get("expected_data_revision", ""))
            report = workflow.rebuild_derived_balances(expected_revision)
        except (ValueError, ApplicationError) as failure:
            message = getattr(failure, "message", "Datenrevision fehlt oder ist ungültig")
            return redirect(url_for("neu_depot_reconciliation_page", date=as_of, depot=depot, error=message), code=303)
        summary = (f"Neuaufbau bei Datenrevision {report.data_revision}: {report.index_points} Indexpunkte, "
                   f"{report.changed_index_points} geändert; {report.report_rows} Report/Wertpapier-Stände, "
                   f"{report.changed_report_rows} geändert. Buchungen und Steuerstände blieben unverändert "
                   f"({report.tax_state_rows} Steuerreferenzen).")
        return redirect(url_for("neu_depot_reconciliation_page", date=as_of, depot=depot, notice=summary), code=303)

    @app.post("/neu/bestand/kurse")
    def neu_fetch_api_prices():
        """Nutzerentscheidung 8. Dezember 2026: „Kurse abrufen“ holt je gehaltenem Wertpapier den letzten Schlusskurs
        der lokalen Kurs-API (``PORTMAN_V10_FX_API_URL``) und speichert ihn (Kern: fetch_api_prices). Nur auf Klick."""
        today = date.today()
        as_of, error = parse_as_of(request.form.get("date"), today)
        step = request.form.get("step", "month")
        step = step if step in dict(STEPS) else "month"
        depot = request.form.get("depot", "")
        if error:
            flash(error)
        else:
            try:
                if request.form.get("online") == "1" and as_of == today:
                    result = workflow.fetch_api_prices(as_of, (depot,) if depot else (), online=True)
                else:
                    result = workflow.fetch_api_prices(as_of, (depot,) if depot else ())
            except (ApplicationError, ValueError) as failure:
                flash(f"Kurse nicht abgerufen: {getattr(failure, 'message', failure)}")
            else:
                if result["api_url"] is None:
                    flash("Keine Kurs-API eingerichtet (Umgebungsvariable PORTMAN_V10_FX_API_URL).")
                else:
                    message = (f"{result['online']} aktuelle Yahoo-Onlinekurse, {result['online_fallback']} Schlusskurse als Rückfall"
                               if "online" in result else f"{result['saved']} Kurse aus der Kurs-API gespeichert")
                    if result["missing"]:
                        message += f", {result['missing']} Wertpapiere ohne Kurs"
                    if result["without_rate"]:
                        message += f", {result['without_rate']} Fremdwährungskurse ohne EZB-Kurs (nicht bewertet)"
                    if result.get("implausible"):
                        message += f", {result['implausible']} Kurse weichen stark vom Reportkurs ab (verworfen)"
                    if "history" in result:
                        # Kursverlauf (Nutzerentscheidung 9. Dezember 2026): Monatsendkurse für den Reiter Rendite.
                        message += f"; Kursverlauf: {result['history']} Monatsend- und Tageskurse gespeichert"
                        if result["history_missing"]:
                            message += f", {result['history_missing']} Wertpapiere ohne Verlauf"
                        if result["split_unknown"]:
                            message += f", {result['split_unknown']} Kurse vor einem Split mit unklarem Verhältnis (verworfen)"
                    if result.get("unreachable"):
                        message += ". Die Kurs-API antwortet nicht; Abruf abgebrochen, bitte später erneut versuchen"
                    flash(message + ".")
        if request.form.get("return_to") == "rendite":
            return redirect(url_for("neu_analysis_page", **neu_page_args(as_of, step, depot), tab="rendite"))
        return redirect(url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, depot)))

    @app.get("/neu/bestand/export.csv")
    def neu_depot_holdings_export():
        """Nutzerwunsch 7. Dezember 2026: die angezeigten Wertpapiere (Depotauswahl und Stichtag der Seite) als CSV mit
        ISIN, WKN, Name, Stückzahl, Kaufwert und Kurs. Dieselben Zeilen wie die Tabelle; Werte als exakter Dezimaltext
        des Kerns, fehlend bleibt leer bzw. „Unbekannt“ (nicht 0). Semikolon, UTF-8 mit BOM."""
        _today, as_of, error, step, _depots, requested_depot = neu_request_state()
        if error:
            abort(400, description=error)
        view = neu_holdings_view(as_of, step, requested_depot)
        if view["error"]:
            abort(400, description=view["error"])

        # Nutzerentscheidung 7. Dezember 2026: im Export steht für fehlende Zahlen „0.0“ (die Seite zeigt weiter „–“).
        missing = "0.0"

        def money_columns(value):
            return (value["text"], value["currency"]) if value else (missing, "")
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
        writer.writerow(("ISIN", "WKN", "Name", "Stückzahl", "Kaufwert", "Währung Kaufwert", "Kurs", "Währung Kurs", "Stück ohne Kaufpreis"))
        for row in view["rows"]:
            export = row["export"]
            quantity = export["quantity"] if export["quantity"] not in (None, "", "Unbekannt") else missing
            writer.writerow((row["isin"] or "", row["wkn"] or "", row["name"], quantity,
                             *money_columns(export["purchase_value"]), *money_columns(export["price"]), export["uncovered"] or ""))
        name = f"depotbestand_{as_of.isoformat()}{'_' + requested_depot if requested_depot else ''}.csv"
        return Response("\ufeff" + buffer.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"})

    def institution_view(as_of, step):
        """Vermögen je Bank aus dem Kern (get_wealth_by_institution), hier nur formatiert, für „Konten & Depots“ (V10-422)."""
        view = {"institutions": (), "wealth": (), "cash": (), "data_revision": None, "error": None}
        try:
            result = workflow.get_wealth_by_institution(as_of)
        except ApplicationError as failure:
            return {**view, "error": failure.message}

        def balance(value, currency):
            # Nur negative Stände hervorheben; positive Bestände sind der Normalfall (wie die Übersicht).
            money = _cent_money_view(value, currency, signed=True)
            return neu_view.money({**money, "tone": money["tone"] if money["tone"] == "negative" else ""} if money else None)

        def total_views(totals):
            return tuple({"amount": balance(total.amount, total.currency),
                          "currency": total.currency, "completeness": total.completeness,
                          "unavailable_count": total.unavailable_count, "value_count": total.value_count,
                          "calculated_count": total.calculated_count}
                         for total in totals)

        def account_view(member):
            account = member.account
            if account.kind == "position":
                url = url_for("depot_holdings_page", date=as_of.isoformat(), step=step, depot=account.account_id)
            else:
                url = url_for("transactions_page", account=[account.account_id], to=as_of.isoformat())
            return {"account_id": account.account_id, "name": account.name, "kind": account.kind,
                    "type": SUBTYPE_LABELS.get(account.subtype, account.subtype), "url": url,
                    "values": tuple({"amount": balance(value.amount, value.currency),
                                     "currency": value.currency, "calculated": value.calculated_count}
                                    for value in member.values)}
        institutions = tuple({"key": f"bank-{index}", "name": item.institution or "Ohne Bankangabe",
                              "group": item.institution.casefold(),
                              "accounts": tuple(account_view(member) for member in item.accounts),
                              "totals": total_views(item.totals)}
                             for index, item in enumerate(result.institutions, 1))
        return {**view, "institutions": institutions, "wealth": total_views(result.wealth), "cash": total_views(result.cash),
                "data_revision": result.data_revision}

    @app.get("/neu/banken")
    def former_institutions_page():
        """Seite „Banken“ entfernt (V10-424): Ihr Inhalt steht in „Konten & Depots“; alte Lesezeichen führen dorthin."""
        return redirect(url_for("accounts_page", **{key: request.args[key] for key in ("date", "step", "move") if key in request.args}))

    ANALYSIS_TABS = (("ueberblick", "Überblick"), ("gewichtung", "Gewichtung"), ("rendite", "Rendite"), ("wertpapiere", "Wertpapiere"), ("kapital", "Kapital"),
                     ("gebuehren", "Gebühren"), ("trades", "Trades"), ("steuern", "Steuern"),
                     ("ziele", "Ist & Soll"), ("simulation", "Simulator"), ("korrelation", "Korrelation"), ("watchlist", "Watchlist"), ("vorschau", "Vorschau"))
    # V10-426: Ist-Stand, Rebalancing und Zielschema sind der Reiter „Ist & Soll“; alte Adressen öffnen den passenden Abschnitt.
    FORMER_TABS = {"schema": "", "rebalancing": "#an-classes", "ist": "#an-check"}
    # Noch nicht umgesetzte Reiter verweisen auf die vorhandene Seite (Nutzerauftrag 8. Dezember 2026: Seite vorbereiten).
    # Seit 10. Dezember 2026 sind alle Reiter umgesetzt; der Verweis bleibt für künftige Reiter.
    ANALYSIS_LINKS: dict = {}
    ASSET_CLASS_LABELS = {"stock": "Aktien", "ETF": "ETF", "fund": "Fonds", "crypto": "Krypto", "bond": "Anleihen",
                          "certificate": "Zertifikate"}

    # Reiter Rendite (Nutzerentscheidung 9. Dezember 2026): Monatsrenditen über alle Jahre dauern einige Sekunden; sie
    # laufen in einem Hintergrund-Thread je Stichtag und Depotauswahl, die Seite zeigt den Fortschritt und lädt neu.
    returns_jobs: dict = {}
    returns_lock = threading.Lock()

    def period_returns_job(as_of: date, depot_ids: tuple[str, ...], date_from: date | None = None) -> dict:
        revision = current_data_revision(-1)
        key = (as_of, depot_ids, date_from)
        with returns_lock:
            job = returns_jobs.get(key)
            # Ein alter Stand aus dem Rechenstand (Stufe 3) gilt nicht als fertig: beim nächsten Aufruf erneut fragen.
            if job is not None and (not job["done"] or (job["revision"] == revision and not job.get("stale"))):
                return dict(job)
            job = {"done": False, "count": 0, "total": 0, "result": None, "error": None, "revision": revision}
            returns_jobs[key] = job
            while len(returns_jobs) > 8:
                returns_jobs.pop(next(iter(returns_jobs)))

        def progress(count, total):
            job["count"], job["total"] = count, total

        def run():
            try:
                job["result"] = workflow.get_period_returns(as_of, depot_ids, "EUR", progress,
                                                            **({"date_from": date_from} if date_from is not None else {}))
                # Nur wo ein alter Stand überhaupt gezeigt wird (Tray mit Hintergrund), kann das Ergebnis veraltet sein.
                status_getter = getattr(workflow, "get_precompute_status", None)
                job["stale"] = (job["result"].data_revision != job["revision"] and status_getter is not None
                                and status_getter().serves_stale)
            except ApplicationError as failure:
                job["error"] = failure.message
            finally:
                job["done"] = True

        worker = threading.Thread(target=run, name="portman-rendite", daemon=True)
        worker.start()
        # Liegt das Ergebnis im Rechenstand (Stufe 3), ist der Auftrag sofort fertig: kurz warten statt „wird berechnet“.
        worker.join(0.5)
        return dict(job)

    profile_history_jobs: dict = {}
    profile_history_lock = threading.Lock()

    def profile_history_job(as_of, date_from, kind):
        revision = current_data_revision(-1)
        key = (as_of, date_from, kind)
        with profile_history_lock:
            job = profile_history_jobs.get(key)
            if job is not None and (not job["done"] or job["revision"] == revision):
                return dict(job)
            job = {"done": False, "result": (), "count": 0, "total": 0, "error": None, "revision": revision}
            profile_history_jobs[key] = job
            while len(profile_history_jobs) > 8:
                profile_history_jobs.pop(next(iter(profile_history_jobs)))

        def progress(count, total):
            job["count"], job["total"] = count, total

        def run():
            try:
                job["result"] = workflow.get_profile_value_history(as_of, date_from, kind, progress)
            except ApplicationError as failure:
                job["error"] = failure.message
            except Exception:
                app.logger.exception("Vermögensverlauf konnte nicht berechnet werden")
                job["error"] = "Vermögensverlauf konnte nicht berechnet werden."
            finally:
                job["done"] = True

        worker = threading.Thread(target=run, name="portman-vermoegensverlauf", daemon=True)
        worker.start()
        worker.join(0.25)
        return dict(job)

    RETURNS_FIRST_YEAR = 2015  # Nutzerauftrag 19.12.2026: Reiter „Rendite“ erst ab 2015

    def analysis_returns_view(as_of: date, depot_ids: tuple[str, ...], granularity: str) -> dict:
        """Renditetabelle (Jahr × Monat bzw. Quartal) und Balken; Werte ausschließlich aus get_period_returns."""
        job = period_returns_job(as_of, depot_ids)
        if not job["done"]:
            return {"pending": True, "count": job["count"], "total": job["total"]}
        if job["error"]:
            return {"pending": False, "error": job["error"]}
        result = job["result"]
        monthly = granularity != "q"
        by_key = ({(item.period_start.year, item.period_start.month): item for item in result.months} if monthly else
                  {(item.period_start.year, (item.period_start.month - 1) // 3 + 1): item for item in result.quarters})
        columns = tuple(range(1, 13)) if monthly else (1, 2, 3, 4)
        headers = neu_view.MONTH_SHORT if monthly else ("Q1", "Q2", "Q3", "Q4")
        rows = []
        for year in sorted(result.years, key=lambda item: item.period_start.year, reverse=True):
            # Nutzerauftrag 19.12.2026: Renditen erst ab 2015 zeigen (nur Anzeige; die Perioden rechnet der Kern unverändert).
            if year.status == "empty" or year.period_start.year < RETURNS_FIRST_YEAR:
                continue
            rows.append({"year": year.period_start.year, "total": neu_view.return_cell(year),
                         "cells": tuple(neu_view.return_cell(by_key.get((year.period_start.year, column)))
                                        for column in columns)})
        periods = [item for item in (result.months if monthly else result.quarters)
                   if item.status != "empty" and item.period_start.year >= RETURNS_FIRST_YEAR]
        if monthly:
            periods = periods[-60:]  # Balken: die letzten fünf Jahre Monate; Quartale über den ganzen Zeitraum
            labels = [f"{neu_view.MONTH_SHORT[item.period_start.month - 1]} {item.period_start.year % 100:02d}" for item in periods]
        else:
            labels = [f"Q{(item.period_start.month - 1) // 3 + 1} {item.period_start.year % 100:02d}" for item in periods]
        statuses = Counter(item.status for item in result.months
                           if item.status != "empty" and item.period_start.year >= RETURNS_FIRST_YEAR)
        return {"pending": False, "error": None, "monthly": monthly, "headers": headers, "rows": tuple(rows),
                "chart": neu_view.return_bars(periods, labels), "statuses": statuses,
                "data_revision": result.data_revision, "first": periods[0].period_start if periods else None}

    def analysis_map_view(perf_map, masters) -> dict:
        """Performance Map: Kachelfläche = Kurswert in EUR, Farbe = Tagesveränderung letzter ÷ vorletzter API-Schlusskurs,
        gruppiert nach Anlageklasse (keine Sektordaten). Werte aus get_performance_map; hier nur Kachelgeometrie."""
        width, height, header = 1000.0, 520.0, 18.0
        groups = [(neu_view._f(group.amount), group.asset_class, group.tiles) for group in perf_map.groups]
        tiles, frames = [], []
        for (_weight, key, group_tiles), gx, gy, gw, gh in neu_view.treemap(groups, 0.0, 0.0, width, height):
            label = ASSET_CLASS_LABELS.get(key, key.capitalize())
            frames.append({"x": f"{gx:.1f}", "y": f"{gy:.1f}", "w": f"{gw:.1f}", "h": f"{gh:.1f}", "label": label,
                           "show": gw > 60})
            inner = [(neu_view._f(tile.amount), tile.instrument_id, tile) for tile in group_tiles]
            for (_value, instrument_id, tile), x, y, w, h in neu_view.treemap(inner, gx + 1, gy + header, gw - 2,
                                                                             max(1.0, gh - header - 1)):
                master = masters.get(instrument_id)
                ratio = tile.day_change_ratio
                text = (neu_view.de_number((ratio * RationalAmount(100)).display(2), min_decimals=2, signed=True) + "\u00a0%"
                        if ratio is not None else "–")
                name = master.name if master is not None else instrument_id[:8]
                tiles.append({"x": f"{x:.1f}", "y": f"{y:.1f}", "w": f"{w:.1f}", "h": f"{h:.1f}",
                              "cx": f"{x + w / 2:.1f}", "cy": f"{y + h / 2:.1f}", "name": name, "change": text,
                              "level": neu_view.return_level(ratio, neu_view.DAY_CHANGE_LEVELS),
                              "known": ratio is not None, "show": w > 64 and h > 30, "small": w < 120 or h < 50,
                              # Zeichen, die in die Kachel passen (Schrift 12 bzw. 9,5 px, rund 0,6 em je Zeichen).
                              "chars": max(4, int((w - 8) / (5.7 if w < 120 or h < 50 else 7.2))),
                              "value": neu_view.money(_cent_rational_view(tile.amount, perf_map.currency)),
                              "days": (f"{neu_view.german_date(tile.previous_price_date)} → {neu_view.german_date(tile.price_date)}"
                                       if ratio is not None and tile.price_date and tile.previous_price_date
                                       else "kein Vortageskurs aus der Kurs-API")})
        return {"tiles": tuple(tiles), "frames": tuple(frames), "width": int(width), "height": int(height),
                "without_change": perf_map.without_change_count, "unvalued": perf_map.unvalued_count}

    def capital_grid_rows(overview) -> list[dict]:
        """Raster oben im Reiter Kapital (Nutzerauftrag 21.12.2026, Grautöne): Netto-Zufluss je Jahr und Monat aus dem
        Kern (capital_net_grid); hier nur Text und Farbstufe nach Betrag (Vorzeichen steht im Text)."""
        from portman_v10.application.capital_overview import capital_net_grid
        from portman_v10.web.dividends import MONTHS, amount_text, level

        zero = RationalAmount(0)

        def size(value):
            return zero - value if value < zero else value

        def signed(value):
            if value is None:
                return "–"
            return ("+" if zero < value else "−" if value < zero else "") + amount_text(size(value))
        grid = capital_net_grid(overview)
        months = [size(value) for _year, values, _total in grid for value in values if value is not None and value is not False]
        totals = [size(total) for _year, _values, total in grid if total is not None]
        top_month = max(months, default=None, key=lambda value: value.numerator / value.denominator)
        top_total = max(totals, default=None, key=lambda value: value.numerator / value.denominator)
        rows = []
        for year, values, total in grid:
            cells = [{"month": MONTHS[index], "none": value is False, "flag": value is None,
                      "text": "" if value is False else signed(value),
                      "level": 0 if value is None or value is False else level(size(value), top_month)}
                     for index, value in enumerate(values)]
            rows.append({"year": year, "cells": cells, "total": signed(total), "total_flag": total is None,
                         "total_level": 0 if total is None else level(size(total), top_total)})
        return rows

    def analysis_capital_view(as_of: date, depot_ids: tuple[str, ...], granularity: str) -> dict:
        """Reiter Kapital (Nutzerentscheidung 9. Dezember 2026, Variante A). Kennzahlen, Kapitalfluss und Jahreszeilen
        rechnet der Kern (get_capital_overview); hier nur Formatierung und Diagrammgeometrie. Der Hintergrundauftrag füllt
        den Monatsspeicher des Kerns, danach liefert get_capital_overview aus dem Zwischenspeicher."""
        job = period_returns_job(as_of, depot_ids)
        if not job["done"]:
            return {"pending": True, "count": job["count"], "total": job["total"]}
        if job["error"]:
            return {"pending": False, "error": job["error"]}
        try:
            overview = workflow.get_capital_overview(as_of, depot_ids, "EUR")
        except ApplicationError as failure:
            return {"pending": False, "error": failure.message}
        if overview is None:
            return {"pending": False, "empty": True}
        currency = overview.currency

        def euro(value, signed=False):
            view = neu_view.money(_cent_rational_view(value, currency, signed=signed), signed=signed)
            return {**view, "text": view["text"].removeprefix("≈").strip()} if view else None

        def label(day):
            return f"{neu_view.MONTH_SHORT[day.month - 1]} {day.year % 100:02d}"

        def tip(inflow, outflow):
            return (f"Zufluss {euro(inflow)['text'] + ' €' if inflow is not None else '– (Bewegung ohne Wert)'}, "
                    f"Abfluss {euro(outflow)['text'] + ' €' if outflow is not None else '– (Bewegung ohne Wert)'}")
        months = overview.months
        chart = neu_view.capital_chart([(label(month.period_start), month.value_end, month.invested) for month in months])
        hits = tuple({**hit, "value": euro(hit["value"]), "invested": euro(hit["invested"])} for hit in chart["hits"])
        chart = {**chart, "hits": hits}
        monthly = granularity != "j"
        flows = overview.month_flows[-60:] if monthly else overview.year_flows
        periods = [(label(flow.label_start) if monthly else str(flow.label_start.year), flow.inflow, flow.outflow,
                    tip(flow.inflow, flow.outflow)) for flow in flows]
        zero = RationalAmount(0)
        years = tuple({"year": row.year, "buys": euro(row.buys), "sells": euro(row.sells), "tin": euro(row.transfers_in),
                       "tout": euro(row.transfers_out), "net": euro(row.net, True), "value": euro(row.value_end),
                       "change": euro(row.change, True),
                       "change_tone": ("" if row.change is None or row.change == zero else
                                       "positive" if zero < row.change else "negative")}
                      for row in reversed(overview.years))
        return {"pending": False, "monthly": monthly, "data_revision": overview.data_revision,
                "grid": capital_grid_rows(overview),
                "value": euro(overview.value), "invested": euro(overview.invested), "unvalued": overview.unvalued_moves,
                "gain": euro(overview.gain, True), "gain_ratio": neu_view.percent_view(overview.gain_ratio),
                "net_12": euro(overview.net_12, True), "net_12_partial": overview.net_12_partial,
                "as_of": label(months[-1].period_start), "first": label(months[0].period_start), "chart": chart,
                "flows": neu_view.flow_bars(periods), "years": years}

    def plain_euro(value, signed=False):
        """Berechneter Eurobetrag auf Cent ohne „≈“ (wie in den übrigen Analysetabellen)."""
        view = neu_view.money(_cent_rational_view(value, "EUR", signed=signed), signed=signed)
        return {**view, "text": view["text"].removeprefix("≈").strip()} if view else None

    def percent_points(value, digits=2, signed=False):
        return neu_view.de_number((value * RationalAmount(100)).display(digits), min_decimals=digits, signed=signed)

    def share_count(value):
        text = value.display(6)
        return neu_view.de_number(text.rstrip("0").rstrip(".") if "." in text else text)

    def class_correlation_view(as_of: date, depot_ids: tuple[str, ...]) -> dict:
        """Korrelation je Anlageklasse und in Stressphasen (V10-359, seit V10-426 im Reiter Korrelation); nur Beschriftung."""
        from portman_v10.application.portfolio_health import joint_pairs
        report = workflow.get_rebalancing(as_of, depot_ids)
        masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}

        def class_label(key):
            return {**ASSET_CLASS_LABELS, "etc": "ETC", "unbekannt": "Ohne Anlageklasse"}.get(key, key)
        def matrix_view(matrix, label):
            if matrix is None:
                return None

            def cell(value):
                if value is None:
                    return {"text": "–", "tone": ""}
                return {"text": neu_view.de_number(f"{value:.2f}", min_decimals=2),
                        "tone": f"corr-{'n' if value < 0 else 'p'}{min(int(abs(value) * 5), 4)}"}
            names = [label(key) for key in matrix.keys]
            return {"names": [{"full": name, "short": name if len(name) <= 18 else name[:17] + "…"} for name in names],
                    "normal": [[cell(value) for value in line] for line in matrix.normal],
                    "stress": [[cell(value) for value in line] for line in matrix.stress]}

        def instrument_name(key):
            return masters[key].name if key in masters else "Wertpapier"
        found = report.correlation
        return {"classes": matrix_view(found.classes, class_label), "positions": matrix_view(found.positions, instrument_name),
                "joint": [(class_label(left), class_label(right)) for left, right in joint_pairs(found.classes)],
                "weeks": found.weeks, "stress_weeks": found.stress_weeks,
                "since": neu_view.german_date(found.since) if found.since else "", "until": neu_view.german_date(found.until) if found.until else "",
                "covered": percent_points(found.covered, 1), "missing": [instrument_name(key) for key in found.missing],
                "data_revision": report.data_revision}

    net_report_memo: dict = {}

    def net_efficiency_report(as_of: date, depot_ids: tuple[str, ...]):
        """Letzten Bericht je Datenstand merken (V10-387): Tranchen laden beim Aufklappen einzeln nach."""
        if getattr(workflow, "results", None) is None:
            return workflow.get_net_efficiency(as_of, depot_ids)
        key = (workflow.get_result_stamp(), date.today(), as_of, depot_ids)
        if net_report_memo.get("key") == key:
            return net_report_memo["value"]
        value = workflow.get_net_efficiency(as_of, depot_ids)
        if workflow.get_result_stamp() == key[0]:
            net_report_memo.update(key=key, value=value)
        return value

    def lot_view(lot) -> dict:
        zero = RationalAmount(0)
        gain = plain_euro(lot.gain, True)
        return {"date": neu_view.german_date(lot.acquired_on) if lot.acquired_on else None, "quantity": share_count(lot.quantity),
                "price": plain_euro(lot.cost / lot.quantity) if lot.cost is not None else None, "cost": plain_euro(lot.cost),
                "value": plain_euro(lot.value),
                "gain": {**gain, "tone": "positive" if zero < lot.gain else "negative" if lot.gain < zero else ""} if gain else None,
                "advance": plain_euro(lot.advance) if lot.advance != zero else None, "taxable": plain_euro(lot.taxable, True)}

    @app.get("/neu/analyse/tranchen")
    def neu_analysis_lots():
        """Kauftranchen einer Position, erst beim Aufklappen geladen (V10-387)."""
        _today, as_of, error, _step, _depots, requested_depot = neu_request_state()
        if error:
            abort(400)
        account_id, _separator, instrument_id = request.args.get("position", "").partition(":")
        try:
            report = net_efficiency_report(as_of, (requested_depot,) if requested_depot else ())
        except ApplicationError as failure:
            return render_template("neu/_tranchen.html", lots=(), problem=failure.message)
        position = next((item for item in report.positions if (item.account_id, item.instrument_id) == (account_id, instrument_id)), None)
        if position is None:
            abort(404)
        return render_template("neu/_tranchen.html", lots=[lot_view(lot) for lot in position.lots], problem=None)

    def analysis_net_view(as_of: date, depot_ids: tuple[str, ...], query: str) -> dict:
        """Reiter Gebühren und Steuern (V10-360, V10-427, V10-491); Werte nur aus get_net_efficiency und simulate_sale."""
        from portman_v10.application.portfolio_health import simulate_sale, unrealized_summary
        job = period_returns_job(as_of, depot_ids)
        if not job["done"]:
            return {"pending": True, "count": job["count"], "total_steps": job["total"], "data_revision": None}
        if job["error"]:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, job["error"])
        report = net_efficiency_report(as_of, depot_ids)
        masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}
        names = account_names()
        zero = RationalAmount(0)

        def name_of(key):
            return masters[key].name if key in masters else "Wertpapier"

        def tone(view, value):
            return {**view, "tone": "positive" if zero < value else "negative" if value < zero else ""} if view else None

        ordered = sorted(report.positions, reverse=True,
                         key=lambda item: item.price * item.quantity if item.price is not None else zero)
        by_key, positions = {}, []
        for item in ordered:
            master = masters.get(item.instrument_id)
            if query and query.casefold() not in f"{name_of(item.instrument_id)} {master.isin if master else ''}".casefold():
                continue
            key = f"{item.account_id}:{item.instrument_id}"
            by_key[key] = item
            positions.append({"key": key, "name": name_of(item.instrument_id), "depot": names.get(item.account_id, "Depot"),
                              "quantity": share_count(item.quantity), "gain": tone(plain_euro(item.gain, True), item.gain),
                              "tax": plain_euro(item.tax), "tax_note": item.tax_note,
                              "advance_gaps": ", ".join(map(str, item.advance_gaps)) if item.tax is not None else "", "problem": item.problem,
                              "legacy_open": item.legacy_open and item.tax is not None, "old_note": item.old_note if item.tax is not None else None,
                              "lots": len(item.lots),
                              "sort": {"wert": str((item.price * item.quantity).display(2)) if item.price is not None else "",
                                       "gewinn": str(item.gain.display(2)) if item.gain is not None else "",
                                       "steuer": str(item.tax.display(2)) if item.tax is not None else ""}})
        sale = sale_error = None
        sale_key, sale_quantity = request.args.get("verkauf", ""), (request.args.get("stueck") or "").strip()
        if sale_key in by_key:
            chosen = by_key[sale_key]
            try:
                quantity = (RationalAmount.from_decimal(format(parse_german_decimal(sale_quantity), "f")) if sale_quantity
                            else chosen.quantity)
                result = simulate_sale(chosen, quantity)
            except ValueError as failure:
                sale_error = str(failure)
            else:
                days = [lot.acquired_on for lot in result.lots if lot.acquired_on]
                sale = {"quantity": share_count(result.quantity), "proceeds": plain_euro(result.proceeds), "cost": plain_euro(result.cost),
                        "gain": plain_euro(result.gain, True), "taxable": plain_euro(result.taxable, True),
                        "advance": plain_euro(result.advance) if result.advance != zero else None, "tax": plain_euro(result.tax),
                        "net": plain_euro(result.net), "lots": len(result.lots),
                        "oldest": neu_view.german_date(min(days)) if days else None,
                        "youngest": neu_view.german_date(max(days)) if days else None,
                        "exemption": percent_points(chosen.exemption, 0) if chosen.exemption is not None and zero < chosen.exemption else None,
                        "tax_free": plain_euro(result.tax_free, True) if result.tax_free != zero and result.tax is not None else None,
                        "old_note": result.old_note if result.tax is not None else None,
                        "legacy_open": result.legacy_open and result.tax is not None, "reason": chosen.problem or chosen.tax_note
                        or ("Mindestens eine Tranche hat keinen Einstand oder der Kurs fehlt." if result.tax is None else None)}
        cost = report.cost
        summary = unrealized_summary(report.positions)
        unrealized = {"gain": tone(plain_euro(summary.gain, True), summary.gain), "tax": plain_euro(summary.tax),
                      "net": plain_euro(summary.net, True), "taxed": summary.taxed, "open": summary.open}
        return {"pending": False, "unrealized": unrealized, "data_revision": report.data_revision, "ter": percent_points(cost.ratio),
                "fund_ter": percent_points(cost.fund_ratio) if cost.fund_ratio is not None else None,
                "ter_cost": plain_euro(cost.yearly), "fund_weight": percent_points(cost.fund_weight, 1),
                "ter_missing": [name_of(key) for key in cost.missing],
                "drag": [{"year": row.year, "gross": neu_view.percent_view(row.gross), "net": neu_view.percent_view(row.net),
                          "drag": percent_points(row.drag) if row.drag is not None else None, "taxes": plain_euro(row.taxes),
                          "advance": plain_euro(row.advance), "complete": row.taxes_complete, "partial": row.partial}
                         for row in reversed(report.drag)],
                "positions": positions, "sale": sale, "sale_error": sale_error, "sale_key": sale_key, "sale_quantity": sale_quantity}

    def parse_german_decimal(text: str) -> Decimal:
        """„1.234,5“ oder „1234.5“; wirft ValueError mit verständlichem Text."""
        value = text.strip().replace(" ", "")
        if "," in value:
            value = value.replace(".", "").replace(",", ".")
        if not re.fullmatch(r"-?\d{1,12}(\.\d{1,8})?", value):
            raise ValueError(f"„{text}“ ist keine gültige Zahl.")
        return Decimal(value)

    @app.post("/neu/analyse/einstellungen")
    def neu_analysis_settings_save():
        """Zielgewichte und Band (Reiter Ist & Soll) oder risikofreier Zins (Kachel Rendite) speichern."""
        current = workflow.get_analysis_settings()
        section = request.form.get("section")
        problem = None
        try:
            if section == "ziele":
                targets = tuple((name.removeprefix("ziel_"), parse_german_decimal(value)) for name, value in request.form.items()
                                if name.startswith("ziel_") and value.strip())
                workflow.save_analysis_settings(dataclass_replace(current, targets=targets, band=parse_german_decimal(request.form.get("band", ""))))
            elif section == "zins":
                workflow.save_analysis_settings(dataclass_replace(current, risk_free=parse_german_decimal(request.form.get("risk_free", ""))))
            else:
                abort(400)
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        if section == "zins":
            if problem:
                flash(problem, "zins")
            pairs = parse_qsl(request.form.get("query", ""), keep_blank_values=True)
            return redirect(url_for("neu_dashboard_page") + ("?" + urlencode(pairs) if pairs else "") + "#db-returns", code=303)
        return redirect(url_for("neu_analysis_page", tab="ziele", date=request.form.get("date") or None,
                                step=request.form.get("step") or None, depot=request.form.get("depot") or None, bereich="klassen",
                                manual_error=problem, manual_ok=None if problem else "Ziele gespeichert") + "#an-classes", code=303)

    def analysis_fees_view(as_of: date, depot_ids: tuple[str, ...], include_sold: bool, query: str) -> dict:
        """ETF- und Fondsgebühren (Reiter Gebühren, Nutzerauftrag 9. Dezember 2026); Werte nur aus get_fund_costs."""
        costs = workflow.get_fund_costs(as_of, depot_ids, "EUR", include_sold)
        masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}

        def amount(value, signed=False):
            # Berechnete Werte, auf Cent gerundet; ohne „≈“ (Tabelle nach Vorlage), exakter Wert bleibt im Tooltip.
            view = neu_view.money(_cent_rational_view(value, costs.currency, signed=signed), signed=signed)
            return {**view, "text": view["text"].removeprefix("≈").strip()} if view else None
        rows = []
        for line in costs.lines:
            master = masters.get(line.instrument_id)
            name = master.name if master is not None else line.instrument_id[:8]
            isin = master.isin if master is not None else None
            if query and query.casefold() not in name.casefold() and not (isin and query.casefold() in isin.casefold()):
                continue
            rows.append({
                "name": name, "isin": isin, "wkn": master.wkn if master is not None else None,
                "asset": ASSET_CLASS_LABELS.get(master.asset_type, master.asset_type) if master is not None else "",
                "current": amount(line.current_value), "average": amount(line.average_value),
                "gain": amount(line.gain, signed=True),
                "gain_ratio": neu_view.percent_view(line.gain_ratio),
                "earnings": amount(line.earnings),
                "earnings_ratio": neu_view.percent_view(line.earnings_ratio),
                "cost": amount(line.cost),
                "ter": neu_view.de_number(line.ter_percent.text, min_decimals=2) if line.ter_percent is not None else None,
                "sold": line.sold, "url": url_for("neu_security_page", instrument_id=line.instrument_id),
                "edit_url": url_for("edit_instrument", instrument_id=line.instrument_id),
            })
        booked = workflow.get_payments(date(as_of.year, 1, 1), as_of, "fees", "month", depot_ids)
        names = account_names()

        def booked_amount(value):
            return neu_view.money(_cent_rational_view(value, booked.currency), signed=False)

        def booked_label(row):
            if row.instrument_id is not None:
                master = masters.get(row.instrument_id)
                return (master.name if master is not None else row.instrument_id[:8],
                        url_for("neu_security_page", instrument_id=row.instrument_id))
            if row.account_id is not None:
                return names.get(row.account_id, row.account_id[:8]), url_for("account_detail", account_id=row.account_id)
            return "ohne Zuordnung", None
        booked_rows = []
        for row in booked.rows:
            name, url = booked_label(row)
            if query and query.casefold() not in name.casefold():
                continue
            booked_rows.append({"name": name, "url": url, "total": booked_amount(row.total),
                                "partial": row.total_completeness != "complete", "kind": "Wertpapier" if row.instrument_id else "Konto"})
        fees_booked = {
            "year": as_of.year, "date_to": as_of.strftime("%d.%m.%Y"), "total": booked_amount(booked.total),
            "partial": booked.total_completeness != "complete", "rows": tuple(booked_rows),
            "months": tuple({"name": MONTH_NAMES[int(period[5:7]) - 1], "amount": booked_amount(value),
                             "partial": status != "complete"}
                            for period, value, status in zip(booked.periods, booked.period_totals, booked.period_completeness)),
            "count": len(booked.entries)}
        return {"rows": tuple(rows), "total": amount(costs.total_cost), "booked": fees_booked,
                "ratio": (neu_view.de_number((costs.cost_ratio * RationalAmount(100)).display(2), min_decimals=2)
                          if costs.cost_ratio is not None else None),
                "missing": len(costs.ter_missing_instrument_ids), "count": len(costs.lines),
                "date_from": costs.date_from.strftime("%d.%m.%Y"), "date_to": costs.as_of.strftime("%d.%m.%Y"),
                "data_revision": costs.data_revision}

    TRADE_KIND_LABELS = {"BUY": "Kauf", "SELL": "Verkauf", "REDEMPTION": "Rückzahlung"}

    def analysis_trades_view(as_of: date, depot_ids: tuple[str, ...], query: str) -> dict:
        """Reiter Trades (10. Dezember 2026). Summen, Status, Ergebnis und Reihenfolge rechnet der Kern
        (get_trade_analysis); hier nur Beschriftung, Formatierung, Suche nach Name/ISIN und Verweise."""
        year = as_of.year
        today = date.today()
        analysis = workflow.get_trade_analysis(year, depot_ids)
        masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}
        names = account_names()

        def euro(value, signed=False):
            return neu_view.money(_cent_rational_view(value, "EUR", signed=signed), signed=signed)

        def fill_url(**scope):
            # Fenster „Daten nachtragen“ (Nutzerauftrag 10. Dezember 2026) für die Trades hinter einer Zahl.
            return url_for("neu_trade_fill", year=year, depot=depot_ids[0] if depot_ids else None,
                           next=url_for("neu_analysis_page", tab="trades", date=as_of.strftime("%d.%m.%Y"),
                                        depot=depot_ids[0] if depot_ids else None, q=query or None), **scope)

        def cell(value, signed=False, **scope):
            partial = value.status in ("incomplete", "unknown")
            return {"amount": euro(value.amount, signed), "partial": partial,
                    "unknown": value.status == "unknown", "present": value.status is not None, "count": value.count,
                    "manual": getattr(value, "manual_count", 0),
                    "fill_url": fill_url(**scope) if scope and (partial or getattr(value, "manual_count", 0)) else None}

        def instrument(instrument_id):
            master = masters.get(instrument_id) if instrument_id else None
            if master is None:
                return {"name": instrument_id[:8] if instrument_id else "ohne Wertpapier", "isin": None, "url": None}
            return {"name": master.name, "isin": master.isin,
                    "url": url_for("neu_security_page", instrument_id=instrument_id)}

        def matches(info):
            folded = query.casefold()
            return not query or folded in info["name"].casefold() or bool(info["isin"] and folded in info["isin"].casefold())

        rows = []
        for item in analysis.by_instrument:
            info = instrument(item.instrument_id)
            if matches(info):
                rows.append({**info, "buys": cell(item.buys, kind="buy", instrument=item.instrument_id or "-"),
                             "sells": cell(item.sells, kind="sell", instrument=item.instrument_id or "-"),
                             "result": cell(item.result, True)})
        trades = []
        for item in analysis.trades:
            info = instrument(item.instrument_id)
            if not matches(info):
                continue
            volume = (euro(item.volume) if item.currency in (None, "EUR")
                      else neu_view.money(_cent_rational_view(item.volume, item.currency)))
            trades.append({
                **info, "date": item.booking_date.strftime("%d.%m.%Y"), "kind": TRADE_KIND_LABELS.get(item.kind, item.kind),
                "is_sell": item.kind != "BUY", "depot": names.get(item.account_id, "") if item.account_id else "",
                "quantity": neu_view.de_number(_quantity_text(item.quantity)) if item.quantity is not None else None, "volume": volume,
                "result": euro(item.result, True) if item.result is not None else None, "result_status": item.result_status,
                "result_reason": item.result_reason, "manual": item.manual, "manual_note": item.manual_note,
                "printed": item.printed,
                "fill_url": fill_url(event=item.event_id) if item.volume is None or item.manual or item.printed else None,
                "booking_url": url_for("transaction_detail", event_id=item.event_id)})
        return {
            "year": year, "buys": cell(analysis.buys, kind="buy"), "sells": cell(analysis.sells, kind="sell"),
            "result": cell(analysis.result, True),
            "gains": euro(analysis.gains, True) if analysis.gains is not None else None,
            "losses": euro(analysis.losses, True) if analysis.losses is not None else None,
            "months": tuple({"name": MONTH_NAMES[month.month - 1], "buys": cell(month.buys, kind="buy", month=month.month),
                             "sells": cell(month.sells, kind="sell", month=month.month)}
                            for month in analysis.months),
            "rows": tuple(rows), "trades": tuple(trades), "foreign_currencies": analysis.foreign_currencies,
            "prev_date": f"31.12.{year - 1}",
            "next_date": (today.strftime("%d.%m.%Y") if year + 1 == today.year else f"31.12.{year + 1}") if year < today.year else None,
            "realized_url": url_for("realized_gains_page", year=year),
            "data_revision": analysis.data_revision}

    # Fenster „Daten nachtragen“ (Nutzerauftrag 10. Dezember 2026): Betrag eines Trades ohne Geldbuchung manuell erfassen,
    # ändern, löschen oder die letzte Änderung rückgängig machen. Speichern, Protokoll und Regeln im Kern
    # (save/delete/undo_manual_trade_amount); die Ansicht wählt nur die Trades hinter der angeklickten Zahl aus.
    def _fill_next(value: str | None) -> str:
        return value if value and value.startswith("/neu") and not value.startswith("//") else url_for("neu_analysis_page", tab="trades")

    @app.get("/neu/nachtragen/trades")
    def neu_trade_fill():
        try:
            year = date(int(request.args.get("year", "")), 1, 1).year
        except (ValueError, OverflowError):
            abort(400, description="Jahr fehlt")
        depot = request.args.get("depot") or None
        kind, month = request.args.get("kind"), request.args.get("month", type=int)
        instrument_id, event_id = request.args.get("instrument"), request.args.get("event")
        error = None
        rows = []
        try:
            analysis = workflow.get_trade_analysis(year, (depot,) if depot else ())
        except ApplicationError as failure:
            analysis, error = None, failure.message
        masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)} if analysis else {}
        names = account_names()

        def fill_state(raw):
            # Protokollstand als Anzeige: Betrag deutsch formatiert, Rückgängig-Kennzeichen übernehmen.
            state = json.loads(raw) if raw and raw != "null" else None
            if not state:
                return None
            view = neu_view.money(_money_view(ExactValue(canonical_decimal(state["amount"])), state["currency"]))
            return {"amount": view["text"] if view else state["amount"], "currency": view["currency"] if view else state["currency"],
                    "note": state.get("note"), "undo_of": state.get("undo_of"), "fee": state.get("purpose") == "fee"}
        for item in analysis.trades if analysis else ():
            if event_id and item.event_id != event_id:
                continue
            if not event_id and not (item.volume is None or item.manual):
                continue
            if kind == "buy" and item.kind != "BUY" or kind == "sell" and item.kind == "BUY":
                continue
            if month and item.booking_date.month != month:
                continue
            if instrument_id and (item.instrument_id or "-") != instrument_id:
                continue
            master = masters.get(item.instrument_id) if item.instrument_id else None
            history = workflow.list_audit_changes("manual_trade_amount", item.event_id, None, 20).items
            rows.append({
                "event_id": item.event_id, "date": item.booking_date.strftime("%d.%m.%Y"),
                "kind": TRADE_KIND_LABELS.get(item.kind, item.kind),
                "name": master.name if master is not None else (item.instrument_id or "ohne Wertpapier")[:20],
                "depot": names.get(item.account_id, "") if item.account_id else "",
                "quantity": neu_view.de_number(_quantity_text(item.quantity)) if item.quantity is not None else None,
                "manual": item.manual, "note": item.manual_note or "",
                "sale": item.kind != "BUY", "fee": item.manual_purpose == "fee", "printed_zero": item.printed_zero,
                "amount_input": neu_view.de_number(item.volume.display(2)) if item.manual and item.volume is not None else "",
                "currency": item.currency or "EUR",
                "history": tuple({"when": change.occurred_at[:16].replace("T", " "), "operation": change.operation,
                                  "before": fill_state(change.before_json), "after": fill_state(change.after_json)}
                                 for change in history),
                "booking_url": url_for("transaction_detail", event_id=item.event_id)})
        return render_template("neu/_nachtragen_trades.html", rows=tuple(rows), error=error,
                               data_revision=current_data_revision(-1), next=_fill_next(request.args.get("next")),
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)))

    @app.post("/neu/nachtragen/trade-amount")
    def neu_trade_fill_save():
        target = _fill_next(request.form.get("next"))
        event_id = request.form.get("event_id", "")
        action = request.form.get("action", "save")
        separator = "&" if "?" in target else "?"
        try:
            expected = int(request.form.get("data_revision", ""))
            if action == "delete":
                workflow.delete_manual_trade_amount(event_id, expected)
                message = "Nachgetragener Betrag gelöscht; der Betrag ist wieder unbekannt."
            elif action == "undo":
                workflow.undo_manual_trade_amount(event_id, expected)
                message = "Letzte Änderung rückgängig gemacht."
            else:
                raw = request.form.get("amount", "").strip().replace(" ", "").replace("\xa0", "").removesuffix("€")
                if "," in raw:
                    raw = raw.replace(".", "").replace(",", ".")
                amount = ExactValue(canonical_decimal(raw))
                workflow.save_manual_trade_amount(ManualTradeAmountInput(
                    event_id, amount, request.form.get("currency", "EUR"), request.form.get("note"), expected,
                    "fee" if request.form.get("purpose") == "fee" else None))
                message = "Betrag übernommen und dauerhaft gespeichert."
        except ValueError:
            return redirect(f"{target}{separator}{urlencode({'manual_error': 'Kein gültiger Betrag (z. B. 49,90).'})}", code=303)
        except ApplicationError as failure:
            return redirect(f"{target}{separator}{urlencode({'manual_error': failure.message})}", code=303)
        return redirect(f"{target}{separator}{urlencode({'manual_ok': message})}", code=303)

    # Reiter Steuern (Nutzerauftrag 9. Dezember 2026, Stufe 1 und 2): nur Anzeige aus get_tax_year_overview,
    # get_tax_summary und forecast_advance_tax. Steuerjahr = Jahr des Stichtags; Filter Steuerbezug statt Depot.
    # Beschriftungen des Reiters Steuern; Schlüssel und Summenregeln stehen im Kern (application/tax_analysis.py).
    TAX_KIND_ROWS = (("tax", "CAPITAL_GAINS_TAX", "Kapitalertragsteuer"), ("tax", "SOLIDARITY_SURCHARGE", "Solidaritätszuschlag"),
                     ("tax", "CHURCH_TAX", "Kirchensteuer"),
                     ("advance_tax", "CAPITAL_GAINS_TAX", "Kapitalertragsteuer auf Vorabpauschale"),
                     ("advance_tax", "SOLIDARITY_SURCHARGE", "Soli auf Vorabpauschale"),
                     ("advance_tax", "CHURCH_TAX", "Kirchensteuer auf Vorabpauschale"),
                     ("tax", "WITHHOLDING_TAX", "Ausländische Quellensteuer"),
                     ("other", "creditable_foreign_tax", "Anrechenbare ausländische Quellensteuer"),
                     ("tax", "TRANSACTION_TAX", "Finanztransaktionssteuer"))
    TAX_TABLE_COLUMNS = (("other", "gross_income", "Ertrag brutto"), ("other", "exemption_order_used", "Freistellung"),
                         ("tax", "CAPITAL_GAINS_TAX", "KapESt"), ("tax", "SOLIDARITY_SURCHARGE", "Soli"),
                         ("advance_tax", "CAPITAL_GAINS_TAX", "KapESt Vorabp."))

    def untaxed_income(year: int, subject) -> dict | None:
        # Erträge ohne Steuerbeleg (12. Dezember 2026): Anzahl offen/bestätigt und Verweis auf das Fenster „Daten nachtragen“.
        if not hasattr(workflow, "list_income_tax_candidates"):
            return None
        items = workflow.list_income_tax_candidates(year, tuple(subject.account_ids) if subject else ())
        if not items:
            return None
        return {"open": sum(not item.confirmed_no_tax for item in items), "confirmed": sum(item.confirmed_no_tax for item in items),
                "fill_url": url_for("neu_income_tax_fill", year=year, subject=subject.tax_subject_id if subject else None,
                                    next=url_for("neu_tax_page", jahr=year, subject=subject.tax_subject_id if subject else None))}

    @app.get("/neu/nachtragen/ertragsteuer")
    def neu_income_tax_fill():
        """Fenster „Daten nachtragen“ für Erträge ohne Abrechnung/Steuermitteilung (12. Dezember 2026): „keine Steuer
        einbehalten“ je Ertrag bestätigen oder aufheben. Regeln, Speicherung und Protokoll im Kern."""
        try:
            year = date(int(request.args.get("year", "")), 1, 1).year
        except (ValueError, OverflowError):
            abort(400, description="Jahr fehlt")
        subject_id = request.args.get("subject") or None
        error, rows = None, []
        try:
            subject = next((item for item in all_pages(workflow.list_tax_subjects) if item.tax_subject_id == subject_id), None) \
                if subject_id and tax_available() else None
            items = workflow.list_income_tax_candidates(year, tuple(subject.account_ids) if subject else ())
        except ApplicationError as failure:
            items, error = (), failure.message
        names = account_names()
        masters = instrument_names()
        for item in items:
            amount = (neu_view.money(_cent_rational_view(item.amount, item.currency, signed=True), signed=True)
                      if item.amount is not None and item.currency else None)
            rows.append({"event_id": item.event_id, "date": item.booking_date.strftime("%d.%m.%Y"),
                         "name": masters[item.instrument_id][0] if item.instrument_id in masters else
                         (item.instrument_id[:8] if item.instrument_id else "ohne Wertpapier"),
                         "account": names.get(item.account_id, "") if item.account_id else "", "amount": amount,
                         "confirmed": item.confirmed_no_tax, "booking_url": url_for("transaction_detail", event_id=item.event_id)})
        return render_template("neu/_nachtragen_ertragsteuer.html", rows=tuple(rows), error=error, year=year,
                               data_revision=current_data_revision(-1), next=_fill_next(request.args.get("next")),
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)))

    @app.post("/neu/nachtragen/ertragsteuer")
    def neu_income_tax_fill_save():
        target = _fill_next(request.form.get("next"))
        separator = "&" if "?" in target else "?"
        confirmed = request.form.get("confirm") == "1"
        try:
            workflow.set_income_tax_confirmation(request.form.get("event_id", ""), confirmed,
                                                 int(request.form.get("data_revision", "")))
        except ValueError:
            return redirect(f"{target}{separator}{urlencode({'manual_error': 'Ungültiger Datenstand; bitte neu laden.'})}", code=303)
        except ApplicationError as failure:
            message = ("Die Daten haben sich inzwischen geändert; bitte neu laden." if failure.code == ErrorCode.STALE_REVISION
                       else failure.message)
            return redirect(f"{target}{separator}{urlencode({'manual_error': message})}", code=303)
        message = "Bestätigt: keine Steuer einbehalten." if confirmed else "Bestätigung aufgehoben; die Steuer ist wieder unbekannt."
        return redirect(f"{target}{separator}{urlencode({'manual_ok': message})}", code=303)

    def analysis_tax_view(as_of: date, subject_id: str | None, *, pots: bool = True, forecast: bool = True) -> dict:
        """Seite „Steuern“ und Analyse-Reiter Steuern (V10-230, V10-427). Alle Summen, Quoten und Reihenfolgen rechnet der
        Kern (get_tax_analysis); hier nur Beschriftung, Formatierung und Verweise. ``pots`` und ``forecast``: nur bei Bedarf."""
        year = as_of.year
        today = date.today()
        accounts_by_id = {account.account_id: account for account in all_accounts()}
        names = {account_id: account.name for account_id, account in accounts_by_id.items()}
        subjects = tuple(all_pages(workflow.list_tax_subjects)) if tax_available() else ()
        subject = next((item for item in subjects if item.tax_subject_id == subject_id), None)
        analysis = workflow.get_tax_analysis(year, subject.tax_subject_id if subject else None)

        def institutions(account_ids):
            return ", ".join(dict.fromkeys(accounts_by_id[value].institution for value in account_ids
                                           if value in accounts_by_id and accounts_by_id[value].institution))
        by_id = {item.tax_subject_id: item for item in subjects}

        def euro(value, signed=False):
            return neu_view.money(_cent_rational_view(value, "EUR", signed=signed), signed=signed)

        def cell(value, signed=False):
            return {"amount": euro(value.amount, signed), "partial": value.status in ("incomplete", "unknown"),
                    "unknown": value.status == "unknown", "present": value.status is not None}

        def percent(ratio, digits):
            return (ratio * RationalAmount(100)).display(digits)

        orders = []
        for row in analysis.orders:
            item = by_id.get(row.tax_subject_id)
            orders.append({
                "id": row.tax_subject_id, "label": item.bank_owner_context if item else row.tax_subject_id[:8], "owner": item.owner_label if item else "",
                "url": url_for("neu_tax_page", ansicht="freistellung", jahr=year, subject=row.tax_subject_id),
                "order": euro(row.order), "used": euro(row.used), "available": euro(row.available),
                "bar": percent(row.used_ratio, 2) if row.used_ratio is not None else None,
                "percent": neu_view.de_number(percent(row.used_ratio, 0)) if row.used_ratio is not None else None,
                "status": row.completeness, "partial": row.completeness != "complete",
                "source_as_of": neu_view.german_date(row.source_as_of) if row.source_as_of else None,
                "bank_available": euro(row.bank_available),
                "bank_as_of": neu_view.german_date(row.bank_as_of) if row.bank_as_of else None,
                "bank_document": url_for("open_document", document_id=row.bank_document_id) if row.bank_document_id else None,
                "bank_differs": row.bank_differs,
                "derived": getattr(row, "derived", False),
            })

        # Monate: Balken und Gesamtsumme enthalten KiSt; sichtbare Spalten zeigen KapESt und Soli.
        cache: dict = {}
        periods, months = [], []
        for month in analysis.months:
            parts = [f"{label} {euro(part.amount)['text'] + ' €' if part.amount is not None else 'unbekannt'}"
                     for part, label in zip(month.withheld_parts, ("KapESt", "Soli")) if part.status is not None]
            tip = " · ".join(parts) if parts else "keine Steuer belegt"
            partial = month.withheld.status in ("incomplete", "unknown")
            if partial:
                tip += " (unvollständig)"
            periods.append((neu_view.MONTH_SHORT[month.month - 1], month.withheld.amount, tip, partial))
            if month.has_data:
                months.append({"name": MONTH_NAMES[month.month - 1], "cells": tuple(cell(value) for value in month.columns),
                               "notices": tuple({
                                   "date": neu_view.german_date(notice.booking_date),
                                   "kind": TAX_KIND_LABELS.get(notice.kind, notice.kind),
                                   "instruments": ", ".join(instrument_label(value, cache)[0] for value in notice.instrument_ids),
                                   "bank": institutions(getattr(notice, "account_ids", ())),
                                   "note": getattr(notice, "note", None),
                                   "url": url_for("transaction_detail", event_id=notice.event_id),
                                   "gross_income": (None if not notice.gross_income.present else
                                                    {"text": "unbekannt", "currency": ""} if notice.gross_income.amount is None else
                                                    euro(notice.gross_income.amount)),
                                   "cells": tuple(None if not part.present else
                                                  {"text": "unbekannt", "currency": "", "derived": False} if part.amount is None
                                                  else {**(euro(part.amount) or {}), "derived": part.derived}
                                                  for part in notice.parts[:2]),
                               } for notice in month.notices)})
        kind_labels = {(ctype, subtype): label for ctype, subtype, label in TAX_KIND_ROWS}
        kinds = tuple({"label": kind_labels.get((row.component_type, row.subtype))
                       or TAX_LABELS.get((row.component_type, row.subtype), row.subtype),
                       "count": row.amount.count, **cell(row.amount)} for row in analysis.kinds)

        # Stufe 3: Steuern je Wertpapier (Kern: Reihenfolge nach einbehaltener Steuer, Sammelzeilen zuletzt).
        special = {"multiple": ("Mehrere Wertpapiere", "Vorgang nennt mehrere Wertpapiere; nicht aufgeteilt"),
                   "none": ("Ohne Wertpapier", "z. B. Zinsen und Kontoabschlüsse")}
        by_instrument = []
        for row in analysis.by_instrument:
            if row.group == "instrument":
                label = instrument_label(row.instrument_id, cache)[0]
                url, hint = url_for("neu_security_page", instrument_id=row.instrument_id), None
            else:
                (label, hint), url = special[row.group], None
            by_instrument.append({"label": label, "url": url, "hint": hint, "group": row.group,
                                  "withheld": cell(row.withheld), "advance": cell(row.advance), "gross": cell(row.gross),
                                  "count": row.count})

        # Stufe 2: Prognose der Vorabpauschale (nur laufendes Jahr) und Abgleich mit der Bank.
        advance_forecast = None
        forecast_getter = getattr(workflow, "forecast_advance_tax", None) if forecast else None
        if forecast_getter is not None:
            try:
                result = forecast_getter(min(as_of, today) if year >= today.year else date(year, 12, 31))
            except ApplicationError as failure:
                advance_forecast = {"error": failure.message}
            else:
                masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}
                advance_forecast = {"error": None, "accrual_year": result.accrual_year, "calendar_year": result.calendar_year,
                            "as_of": neu_view.german_date(result.as_of), "lines": len(result.lines),
                            "details": tuple({
                                "instrument": masters[line.instrument_id].name if line.instrument_id in masters else line.instrument_id[:8],
                                "instrument_url": url_for("neu_security_page", instrument_id=line.instrument_id),
                                "depot": names.get(line.depot_account_id, line.depot_account_id),
                                "units": neu_view.de_number(line.units.display(4)) if line.units is not None else None,
                                "price_start": neu_view.de_number(line.price_start.display(4)) if line.price_start is not None else None,
                                "price_estimate": neu_view.de_number(line.price_estimate.display(4)) if line.price_estimate is not None else None,
                                "rate": percent_text(line.base_rate) if line.base_rate is not None else None,
                                "advance": euro(line.estimated_advance), "upper": euro(line.upper_advance),
                                "weighted_units": neu_view.de_number(line.weighted_units.display(4)) if line.weighted_units is not None else None,
                                "taxable": euro(line.estimated_taxable),
                                "quota": percent_text(line.partial_exemption_rate) if line.partial_exemption_rate is not None else None,
                                "reasons": line.reasons,
                            } for line in result.lines),
                            "subjects": tuple({
                                "label": item.label,
                                "taxable": euro(item.estimated_taxable), "upper_taxable": euro(item.upper_taxable),
                                "exemption": euro(RationalAmount.from_decimal(item.exemption_available.text))
                                if item.exemption_available is not None else None,
                                "tax": euro(item.estimated_tax), "upper_tax": euro(item.upper_tax),
                                "capital_gains_tax": euro(item.estimated_capital_gains_tax),
                                "solidarity_surcharge": euro(item.estimated_solidarity_surcharge),
                                "exemption_after_estimate": euro(item.exemption_after_estimate),
                                "cash_accounts": ", ".join(names.get(value, value) for value in item.cash_account_ids) or None,
                                "reasons": item.reasons,
                            } for item in result.subjects
                                if subject is None or item.tax_subject_id == subject.tax_subject_id)}
        checks = tuple({
            "kind": {"gap": "Lücke", "explained": "Erklärt", "booking_mismatch": "Buchung", "zero_order_used": "Auftrag 0 €"}.get(check.kind, check.kind),
            "explained": check.kind == "explained", "message": check.message,
            "as_of": neu_view.german_date(check.as_of) if check.as_of else None,
            "documents": tuple(url_for("open_document", document_id=value) for value in check.document_ids),
            "event_url": url_for("transaction_detail", event_id=check.event_id) if check.event_id else None,
        } for check in analysis.checks)  # Kern: offene Hinweise zuerst
        # Baader B6: Jahressummen laut Bank (Erträgnisaufstellung); Abgleich und Abweichung rechnet der Kern.
        # Jahressummen je Bank und Jahr (20.12.2026): ohne Bescheinigung nur die selbst berechnete Portman-Summe.
        bank_sums = tuple({
            # Portman-Karte je Kundennummer wie die Bescheinigung beschriften (20.12.2026), sonst mit den Inhabern.
            "depot": (f"Kundennummer {entry.record.customer_reference}" if entry.record.customer_reference
                      else by_id[entry.tax_subject_id].owner_label if entry.tax_subject_id in by_id else "Steuerbezug")
            if getattr(entry, "portman_only", False) else
            names.get(entry.record.depot_account_id) or entry.record.depot_reference
            or (f"Kundennummer {entry.record.customer_reference}" if entry.record.customer_reference else "Depot nicht zugeordnet"),
            "portman_only": getattr(entry, "portman_only", False),
            "bank": {"baader": "Baader Bank", "renault": "Renault Bank direkt", "bank_of_scotland": "Bank of Scotland"}.get(
                entry.record.bank, entry.record.bank),
            "period": f"{neu_view.german_date(entry.record.period_start)} – {neu_view.german_date(entry.record.period_end)}",
            "document": url_for("open_document", document_id=entry.record.document_id) if entry.record.document_id else None,
            "rows": tuple({"label": row.label, "line": row.form_line,
                           "bank": euro(row.bank, signed=True) if row.bank is not None else None,
                           "portman": euro(row.portman) if row.portman is not None else None, "differs": row.differs,
                           # Jahressummen-Abgleich (19.12.2026): belegte Ursache aus dem Kern, „erklärt“ nur bei voller Erklärung.
                           "note": getattr(row, "note", None), "explained": getattr(row, "explained", False)}
                          for row in entry.rows),
            "compared": any(row.portman is not None or getattr(row, "note", None) for row in entry.rows),
        } for entry in getattr(analysis, "bank_sums", ()))
        # V10-231: Kernabgleich der Verlusttöpfe. Referenzstände bleiben getrennt von der
        # Fortschreibung; mehrdeutige Kontenzuordnungen werden nicht zusammengeführt.
        loss_offsets = None
        if pots and hasattr(workflow, "list_loss_offsets") and hasattr(workflow, "get_realized_gains"):
            settings_getter = getattr(workflow, "get_tax_institution_setting", None)
            try:
                tax_accounts = all_accounts()
                institutions = sorted({item.institution.strip() for item in tax_accounts
                                       if item.institution and item.institution.strip()}, key=str.casefold)
                settings = tuple(settings_getter(institution) for institution in institutions) if settings_getter else ()
                review_data = loss_offset_view(year, tax_accounts, subjects, settings)
            except ApplicationError:
                review_data = None
            if review_data is not None:
                reviews = review_data["review"]
                if subject is not None:
                    reviews = tuple(row for row in reviews if row.scope_id == subject.tax_subject_id
                                    or row.scope_id in subject.account_ids)
                account_ids = {item.account_id for item in tax_accounts}
                loss_offsets = {
                    "error": review_data["review_error"], "banks": review_data["banks"],
                    "rows": tuple({
                        "bank": row.bank, "owner": row.owner,
                        "unresolved": row.scope_id in account_ids,
                        "pot": {"STOCK_LOSSES": "Aktienverlusttopf", "OTHER_LOSSES": "allgemeiner Verlusttopf",
                                "FOREIGN_TAX": "Quellensteuertopf"}.get(row.pot, row.pot),
                        # Ohne jeden Stand (z. B. Festgeldkonten ohne Steuerbezug) stehen Töpfe eingeklappt am Ende.
                        "known": row.current is not None or row.bank_balance is not None or bool(row.comparisons),
                        "current": euro(row.current),
                        "current_date": neu_view.german_date(row.current_date) if row.current_date else None,
                        "opening_date": neu_view.german_date(row.opening_date) if row.opening_date else None,
                        "opening_source": row.opening_source, "opening_amount": euro(row.opening_amount),
                        "opening_superseded": row.manual_opening is not None and row.opening_source != "manuell",
                        "opening_form": review_data["opening_forms"].get((row.bank.casefold(), row.scope_id, row.pot)),
                        "paid": euro(row.foreign_tax_paid), "creditable": euro(row.foreign_tax_creditable),
                        "credited": euro(row.foreign_tax_credited),
                        "bank_balance": {"text": neu_view.de_number(row.bank_balance.text, min_decimals=2), "currency": "€"} if row.bank_balance else None,
                        "bank_date": neu_view.german_date(row.as_of),
                        "bank_document": url_for("open_document", document_id=row.document_id) if row.document_id else None,
                        "calculated_at_reference": euro(row.calculated_at_reference),
                        "difference": euro(row.difference, signed=True), "reason": row.reason,
                        "comparisons": tuple({
                            "date": neu_view.german_date(point.day),
                            "before": neu_view.de_number(point.before.text, min_decimals=2) if point.before else None,
                            "amount": neu_view.de_number(point.amount.text, min_decimals=2),
                            "calculated": euro(point.calculated), "difference": euro(point.difference, signed=True),
                            "status": point.evidence_status or point.reason,
                            "document": url_for("open_document", document_id=point.document_id) if point.document_id else None,
                            # V10-339 auch in /neu: belegter späterer Ausgleich erklärt die Stichtagsdifferenz.
                            "timing": {
                                "label": "Steuerausgleich" if point.timing_adjustment.source == "TAX_ADJUSTMENT" else "Verlustverrechnung",
                                "date": neu_view.german_date(point.timing_adjustment.day),
                                "document": url_for("open_document", document_id=point.timing_adjustment.document_id),
                            } if point.timing_adjustment else None,
                        } for point in row.comparisons),
                    } for row in reviews),
                }
        return {
            "year": year, "subjects": tuple({"id": item.tax_subject_id, "label": f"{item.bank_owner_context} · {item.owner_label}"}
                                            for item in subjects),
            "subject": subject.tax_subject_id if subject else None,
            "withheld": cell(analysis.withheld), "gross": cell(analysis.gross),
            "creditable": cell(analysis.creditable), "advance_tax": cell(analysis.advance_tax),
            "exemption_used": euro(analysis.exemption_used), "exemption_order": euro(analysis.exemption_order),
            "orders": tuple(orders), "has_orders": any(row.order is not None for row in analysis.orders),
            "chart": neu_view.amount_bars(periods), "months": tuple(months), "kinds": kinds,
            "by_instrument": tuple(by_instrument),
            "truncated": analysis.truncated, "foreign_currencies": analysis.foreign_currencies,
            "forecast": advance_forecast, "checks": checks, "deviations": analysis.open_check_count, "bank_sums": bank_sums,
            "checked_states": analysis.checked_states,
            "columns": tuple(label for _ctype, _subtype, label in TAX_TABLE_COLUMNS),
            "manage_url": url_for("neu_tax_page", ansicht="einstellungen", jahr=year), "data_revision": analysis.data_revision,
            "untaxed": untaxed_income(year, subject),
            "loss_offsets": loss_offsets,
        }

    def annual_forecast_view(as_of: date, depot_id: str | None, depots) -> dict:
        """Jahresvorschau (Erträge und Steuern) für die Reiter Vorschau und Steuern; Werte nur aus build_annual_forecast."""
        from portman_v10.application.annual_forecast import ForecastAmount, build_annual_forecast
        forecast = build_annual_forecast(workflow, as_of, depot_id)

        def format_amount(value):
            return {"money": plain_euro(value.amount), "incomplete": value.incomplete}

        def plain(value):
            return {"money": plain_euro(value), "incomplete": value is None}
        fields = ("dividends", "interest", "income", "advance", "taxable_advance", "taxes",
                  "advance_tax", "income_tax", "net_income")
        view = {key: format_amount(getattr(forecast, key)) for key in fields}
        view.update(year=forecast.year, basis_from=neu_view.german_date(forecast.basis_from),
                    basis_to=neu_view.german_date(forecast.basis_to), data_revision=forecast.data_revision)
        view["months"] = [
            dict(month=row.month, dividends=format_amount(row.dividends), interest=format_amount(row.interest),
                 income=format_amount(row.income), announced=row.announced)
            for row in forecast.months]
        view["subjects"] = [
            dict(label=row.label, income=format_amount(row.taxable_income), advance=format_amount(row.taxable_advance),
                 exemption=plain(row.exemption), advance_tax=plain(row.advance_tax), income_tax=plain(row.income_tax),
                 total=plain(row.total_tax), reasons=row.reasons) for row in forecast.tax_subjects]
        ids = tuple({row.instrument_id for row in (*forecast.dividend_lines, *forecast.advance_lines) if row.instrument_id})
        names = {item.instrument_id: item.name for item in (workflow.get_instruments(ids) if ids else ())}
        depot_names = {item.account_id: item.name for item in depots}
        view["dividend_lines"] = [
            dict(name=names.get(row.instrument_id, "Unbekanntes Wertpapier"),
                 amount=format_amount(ForecastAmount(row.estimate, row.completeness != "complete")))
            for row in forecast.dividend_lines if row.estimate != RationalAmount(0)]
        view["advance_lines"] = [
            dict(name=names.get(row.instrument_id, "Unbekanntes Wertpapier"),
                 depot=depot_names.get(row.depot_account_id, row.depot_account_id),
                 amount=plain(row.estimated_advance), taxable=plain(row.estimated_taxable), reasons=row.reasons)
            for row in forecast.advance_lines]
        return view

    @app.get("/neu/analyse")
    def neu_analysis_page():
        """Portfolioanalyse (Nutzerauftrag 8. Dezember 2026, Aufbau nach Vorlage des Nutzers): Filterleiste, Reiter,
        Reiter „Gewichtung“ mit Anteilen am Kurswert je Wertpapier, Anlageklasse und Depot (Kern: portfolio_weights).
        Die übrigen Reiter sind vorbereitet und verweisen auf die vorhandenen Seiten."""
        today, as_of, error, step, depots, requested_depot = neu_request_state()
        tab = request.args.get("tab", "gewichtung")
        if tab in FORMER_TABS:
            return redirect(url_for("neu_analysis_page", **{**request.args.to_dict(), "tab": "ziele"}) + FORMER_TABS[tab])
        if tab == "steuern" and request.args.get("subject"):  # V10-427: Auswahl des Steuerbezugs gibt es nur auf der Seite „Steuern“
            return redirect(url_for("neu_tax_page", ansicht="belege", jahr=as_of.year, subject=request.args["subject"]))
        if tab == "netto" and "verkauf" in request.args:  # V10-427: Verkaufssimulation steht jetzt im Reiter Steuern
            return redirect(url_for("neu_analysis_page", **{**request.args.to_dict(), "tab": "steuern"}) + "#an-sale")
        if tab == "netto":  # V10-491: „Kosten“ steht oben im Reiter Gebühren
            return redirect(url_for("neu_analysis_page", **{**request.args.to_dict(), "tab": "gebuehren"}))
        tab = tab if tab in dict(ANALYSIS_TABS) else "gewichtung"
        overview = everyday_view(request.args.get("ansicht")) if tab == "ueberblick" else None
        error = error or (overview["error"] if overview else None)
        move = request.args.get("move")
        if move in {"previous", "next", "today"}:
            as_of = today if move == "today" else shift(as_of, step, -1 if move == "previous" else 1)
        query = (request.args.get("q") or "").strip()
        sections, summary, unvalued, data_revision = (), None, (), None
        returns_view = map_view = fees_view = capital_view = tax_view = trades_view = forecast_view = None
        class_corr = net_view = concentration_view = corr_view = returns_table = None
        corr_years = 1 if request.args.get("jahre") == "1" else 3
        watch_choice = request.args.get("watch") if request.args.get("watch") in {"0", "1"} else None
        watch_on = tab in SWITCH_TABS and (watch_choice or request.cookies.get(WATCH_COOKIE)) == "1"
        watch_view = watch_plan = plan = None
        if tab == "watchlist" or (watch_on and tab == "wertpapiere"):
            try:
                watch_view = watchlist_view(as_of, query)
            except ApplicationError as failure:
                error = error or failure.message
        if tab == "korrelation":
            from portman_v10.web.correlation import correlation_view
            try:
                names = {item.instrument_id: item.name for item in all_pages(workflow.list_instruments)}
                if watch_on:
                    names.update((row.item.key, f"{row.item.name} (Watchlist)") for row in workflow.get_watchlist(as_of))
                corr_view = correlation_view(workflow.get_position_correlation(as_of, (requested_depot,) if requested_depot else (), corr_years, watchlist=watch_on),
                                             names, percent_points, query)
                data_revision = corr_view["data_revision"]
                class_corr = class_correlation_view(as_of, (requested_depot,) if requested_depot else ())
            except ApplicationError as failure:
                error = error or failure.message
        if tab in {"gebuehren", "steuern"}:
            try:
                net_view = analysis_net_view(as_of, (requested_depot,) if requested_depot else (), query)
                data_revision = net_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        scheme_view = check_view = None
        if tab == "ziele":
            scope = (requested_depot,) if requested_depot else ()
            try:
                scheme_view = target_scheme_view(as_of, scope, query)
                check_view = portfolio_check_view(as_of, scope, query)
                data_revision = check_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        plan_view = None
        if tab == "simulation":
            try:
                plan_view = rebalancing_view(depots)
                data_revision = plan_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        include_sold = request.args.get("sold") == "1"
        if tab in {"vorschau", "steuern"}:
            try:
                forecast_view = annual_forecast_view(as_of, requested_depot, depots)
                data_revision = forecast_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        if tab == "steuern":
            try:
                # Steuern laufen je Bank und Inhaber: ein gewähltes Depot zeigt die Übersicht seines Steuerbezugs.
                owner = next((item.tax_subject_id for item in all_pages(workflow.list_tax_subjects)
                              if requested_depot in item.account_ids), None) if requested_depot and tax_available() else None
                tax_view = analysis_tax_view(as_of, owner, forecast=False)
                data_revision = tax_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        if tab == "kapital":
            capital_view = analysis_capital_view(as_of, (requested_depot,) if requested_depot else (),
                                                 request.args.get("cp", "m"))
            data_revision = capital_view.get("data_revision")
        if tab == "trades":
            try:
                trades_view = analysis_trades_view(as_of, (requested_depot,) if requested_depot else (), query)
                data_revision = trades_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        if tab == "gebuehren":
            try:
                fees_view = analysis_fees_view(as_of, (requested_depot,) if requested_depot else (), include_sold, query)
                data_revision = fees_view["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        if tab == "wertpapiere":
            try:
                returns_table = security_returns_view(as_of, requested_depot, include_sold, query)
                data_revision = returns_table["data_revision"]
            except ApplicationError as failure:
                error = error or failure.message
        if tab == "rendite":
            depot_ids = (requested_depot,) if requested_depot else ()
            returns_view = analysis_returns_view(as_of, depot_ids, request.args.get("rp", "m"))
            if not returns_view["pending"]:
                try:
                    masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}
                    map_view = analysis_map_view(workflow.get_performance_map(as_of, depot_ids, "EUR"), masters)
                except ApplicationError as failure:
                    error = error or failure.message
                data_revision = returns_view.get("data_revision")
        if tab == "gewichtung":
            try:
                weighting = workflow.get_portfolio_weighting(as_of, (requested_depot,) if requested_depot else (), "EUR",
                                                             neu_view.DONUT_SLOTS)
                masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}
                held_ids = {entry.key for entry in weighting.dimensions[0].groups}
                if watch_on:      # V10-463: gedachte Käufe der Watchlist; gilt bis in X-Ray und die weiteren Gewichtungen
                    plan = plan_weighting(weighting, masters, workflow.get_watchlist(as_of), neu_view.DONUT_SLOTS)
                    if plan is not None:
                        weighting, masters, watch_plan = plan.weighting, plan.masters, watch_plan_view(plan)
            except ApplicationError as failure:
                error = error or failure.message
            else:
                # Gewichtung rechnet der Kern (get_portfolio_weighting); hier nur Beschriftung und Darstellung.
                data_revision = weighting.data_revision
                from portman_v10.application.portfolio_health import concentration
                spread = concentration([entry.ratio for item in weighting.dimensions if item.key == "asset" for entry in item.groups])
                names = {**{depot.account_id: depot.name for depot in depots}, PLAN_DEPOT: "Watchlist (gedacht)"}

                def instrument_label(instrument_id):
                    master = masters.get(instrument_id)
                    return master.name if master is not None else instrument_id[:8]

                def percent_text(ratio):
                    return neu_view.de_number((ratio * RationalAmount(100)).display(2), min_decimals=2)
                if spread is not None:
                    concentration_view = {"largest": percent_text(spread.largest), "top5": percent_text(spread.top5),
                                          "top10": percent_text(spread.top10),
                                          "effective": neu_view.de_number(format(spread.effective, ".1f"), min_decimals=1)}
                titles = {"asset": ("Nach Wertpapier", instrument_label),
                          "klasse": ("Nach Anlageklasse", lambda key: ASSET_CLASS_LABELS.get(key, key.capitalize())),
                          "depot": ("Nach Depot", lambda key: names.get(key, f"Depot {key[:8]}")),
                          "waehrung": ("Nach Kurswährung", lambda key: key)}
                built = []
                for dimension in weighting.dimensions:
                    key = dimension.key
                    title, label = titles[key]
                    entries = []
                    for index, entry in enumerate(dimension.groups):
                        master = masters.get(entry.key) if key == "asset" else None
                        entries.append({
                            "label": label(entry.key), "slot": index + 1 if index < neu_view.DONUT_SLOTS else None,
                            "percent": percent_text(entry.ratio), "bar": (entry.ratio * RationalAmount(100)).display(2),
                            "amount": neu_view.money(_cent_rational_view(entry.amount, weighting.currency)),
                            "calculated": entry.calculated_count, "count": entry.holding_count,
                            "isin": master.isin if master is not None else None,
                            "url": (url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, entry.key))
                                    if key == "asset" and entry.key in held_ids else url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, entry.key))
                                    if key == "depot" and entry.key != PLAN_DEPOT else None),
                        })
                    # Ringdiagramm: die ersten Gruppen in fester Farbreihenfolge, der Rest (Kern: other_ratio) als „Sonstige“.
                    shown = dimension.groups[:neu_view.DONUT_SLOTS]
                    ratios = [entry.ratio for entry in shown] + ([dimension.other_ratio] if dimension.other_ratio is not None else [])
                    segments = []
                    for index, geometry in enumerate(neu_view.donut_segments(ratios)):
                        if geometry is None:
                            continue
                        other = index >= len(shown)
                        segments.append({**geometry, "slot": None if other else index + 1,
                                         "label": f"Sonstige ({dimension.other_count})" if other else entries[index]["label"],
                                         "amount": (neu_view.money(_cent_rational_view(dimension.other_amount, weighting.currency)) if other
                                                    else entries[index]["amount"]),
                                         "percent": percent_text(ratios[index])})
                    visible = [entry for entry in entries if not query or query.casefold() in entry["label"].casefold()
                               or (entry["isin"] and query.casefold() in entry["isin"].casefold())]
                    built.append({"key": key, "title": title, "entries": tuple(visible), "segments": tuple(segments),
                                  "group_count": len(entries),
                                  "total": neu_view.money(_cent_rational_view(dimension.total, weighting.currency)),
                                  "calculated": dimension.calculated_count})
                    if key == "asset":
                        unvalued = tuple(instrument_label(instrument_id) for instrument_id in dimension.unvalued_instrument_ids)
                sections = tuple(built)
                summary = {"assets": sections[0]["group_count"], "classes": sections[1]["group_count"],
                           "depots": sections[2]["group_count"], "currencies": sections[3]["group_count"]}
        # „Weitere Gewichtungen“ unter dem Wertpapierdiagramm (Nutzerwunsch 8. Dezember 2026): eine Dimension je Reiter.
        # Sektor und X-Ray verwenden die aufgelösten Depotpositionen des Datenservers.
        # Schalter X-Ray (V10-391): an = Fonds in ihre Unternehmen zerlegt, aus = jeder Fonds zählt als eine Position.
        look_dims = {"sektor": "Sektor", "branche": "Branche", "region": "Region", "land": "Land", "groesse": "Unternehmensgröße"}
        dim = request.args.get("dim", "klasse")
        old_link = dim == "xray"  # früherer Reiter X-Ray
        dim = "klasse" if old_link else dim
        xray_choice = request.args.get("xray") if request.args.get("xray") in {"0", "1"} else None
        xray_on = old_link or (xray_choice or request.cookies.get("v10_xray")) != "0"
        # Der erste Abruf beim Datenserver dauert: ohne Bedarf der gewählten Gewichtung lädt die Wertpapierliste nach.
        xray_load = xray_on and (old_link or dim in look_dims or request.args.get("laden") == "1")
        asset_section, xray_error = sections[0] if sections else None, None
        further = {section["key"]: section for section in sections[1:]}
        if xray_prefetch and sections and tab == "gewichtung" and not xray_on and dim not in look_dims:
            # Die Datenserverliste braucht beim ersten Abruf über 10 s: beim Öffnen vorladen, damit der Reiterwechsel
            # den Zwischenspeicher trifft (Leistung „Weitere Gewichtungen“, 20.12.2026). Nur im echten Start (main), damit
            # Tests den globalen Depotstand des Datenservers nicht überschreiben.
            try:
                warm_holdings = workflow.get_depot_holdings(as_of, (requested_depot,) if requested_depot else (),
                                                            include_history=False, include_closed=False,
                                                            include_combined=True, include_costs=False, include_evidence=False)
                workflow.warm_xray_positions(weighting, plan.holdings(warm_holdings) if plan else warm_holdings, masters, holdings_as_of=as_of)
            except Exception:  # noqa: BLE001 - Vorladen ist optional
                pass
        if sections and (xray_load or dim in look_dims):
            try:
                holdings = workflow.get_depot_holdings(as_of, (requested_depot,) if requested_depot else (),
                                                       include_history=False, include_closed=False,
                                                       include_combined=True, include_costs=False, include_evidence=False)
                result = workflow.get_xray_positions(weighting, plan.holdings(holdings) if plan else holdings, masters, all_positions=True,
                                            industry_groups=dim == "branche", geography=dim in {"region", "land"}, market_caps=dim == "groesse", market_cap_as_of=as_of if dim == "groesse" else None, holdings_as_of=as_of)
                from portman_v10.application.sector_analysis import UNCLASSIFIED, row_ratio, sector_groups, undissolved_rows
                unresolved_funds = [
                    {"name": fund["name"], "percent": neu_view.de_number(format(Decimal(str(fund["weight_pct"])), ".2f"), min_decimals=2)}
                    for fund in result.get("unresolved_funds", ()) if fund["weight_pct"] > 0
                ]
                if xray_load:
                    entries, ratios = [], []
                    resolved = sorted(((row_ratio(row), row) for row in result["rows"]), key=lambda item: item[0], reverse=True)
                    resolved = [(ratio, row) for ratio, row in resolved if ratio.numerator > 0]
                    for index, (ratio, row) in enumerate(resolved[:25]):
                        ratios.append(ratio)

                        def contribution_view(name, value, as_of=None):
                            contribution = (RationalAmount.from_decimal(format(Decimal(str(value)), "f")) / RationalAmount(100)
                                            if value is not None else None)
                            return {"name": name, "as_of": as_of,
                                    "depot_percent": percent_text(contribution) if contribution is not None else None,
                                    "position_percent": percent_text(contribution / ratio) if contribution is not None else None}

                        funds = [contribution_view(fund["name"], fund.get("contribution_pct"), fund.get("as_of"))
                                 for fund in row.get("funds", ()) if fund.get("allocation_pct", 0) > 0]
                        direct_holding = row.get("direct_holding")
                        direct = contribution_view("Direkt gehalten", direct_holding.get("contribution_pct") if direct_holding else 0)
                        entries.append({"label": row["name"], "slot": index + 1,
                                        "percent": percent_text(ratio), "bar": (ratio * RationalAmount(100)).display(2),
                                        "amount": neu_view.money(_cent_rational_view(weighting.dimensions[0].total * ratio, "EUR")),
                                        "calculated": 0, "count": len(funds), "isin": row.get("isin"), "url": None,
                                        "funds": funds, "direct": direct})
                    shown = ratios
                    remainder = RationalAmount(1) - sum(shown, RationalAmount(0))
                    chart_ratios = shown + [remainder]
                    segments = []
                    for index, geometry in enumerate(neu_view.donut_segments(chart_ratios)):
                        if geometry is None:
                            continue
                        other = index >= len(shown)
                        segments.append({**geometry, "slot": None if other else index + 1,
                                         "label": "Sonstige / nicht aufgelöst" if other else entries[index]["label"],
                                         "amount": (neu_view.money(_cent_rational_view(weighting.dimensions[0].total * remainder, "EUR")) if other
                                                    else entries[index]["amount"]),
                                         "percent": percent_text(chart_ratios[index])})
                    found = [entry for entry in entries if not query or query.casefold() in entry["label"].casefold()
                             or (entry["isin"] and query.casefold() in entry["isin"].casefold())]
                    asset_section = {"key": "xray", "title": "Nach Unternehmen (25 größte)", "entries": found, "segments": segments,
                                     "total": sections[0]["total"], "calculated": 0, "as_of": result.get("data_as_of"),
                                     "unresolved_funds": unresolved_funds}
                    spread = concentration([ratio for ratio, _row in resolved])
                    if spread is not None:
                        concentration_view = {"largest": percent_text(spread.largest), "top5": percent_text(spread.top5),
                                              "top10": percent_text(spread.top10), "resolved": True,
                                              "effective": neu_view.de_number(format(spread.effective, ".1f"), min_decimals=1)}
                if dim in look_dims:
                    if not xray_on:
                        from portman_v10.application.portfolio_check import FUND_CLASSES
                        from portman_v10.application.security_details import apply_details
                        held = ((masters[group.key], group.ratio) for group in weighting.dimensions[0].groups)
                        result = {**result, "rows": undissolved_rows(
                            [(master.name, master.isin, ratio, master.asset_type in FUND_CLASSES) for master, ratio in held], result["rows"])}
                        result["rows"] = apply_details(result["rows"], workflow.get_security_details())
                    if dim in {"region", "land"}:
                        from portman_v10.application.region_analysis import region_groups, country_groups
                        groups = (region_groups if dim == "region" else country_groups)(result["rows"])
                    elif dim == "groesse":
                        from portman_v10.application.company_size_analysis import size_groups
                        groups = size_groups(result["rows"], as_of)
                    else:
                        groups = sector_groups(result["rows"], dimension="industry" if dim == "branche" else "sector")

                    from portman_v10.application.sector_analysis import MANUAL
                    from portman_v10.application.security_details import details_key

                    def member_views(positions, unassigned=False):
                        members = [{"name": position.name, "isin": position.isin,
                                    "percent": neu_view.de_number((position.ratio * RationalAmount(100)).display(4), min_decimals=4),
                                    "classification_source": position.classification_source}
                                   for position in positions]
                        # Eingabe von Hand: bei eigenen Angaben und den 50 größten nicht zugeordneten Unternehmen (Seitengröße).
                        for index, member in enumerate(members):
                            if member["classification_source"] == MANUAL or (
                                    unassigned and index < 50 and member["name"] != "Nicht aufgelöster Depotanteil"):
                                member["edit_url"] = url_for("instruments_page", wertpapier=details_key(member["isin"], member["name"]),
                                                             name=member["name"], dim=dim, _anchor="details-form")
                        if dim == "groesse":
                            for member, position in zip(members, positions):
                                value = position.market_cap_eur
                                member["market_cap"] = None
                                if value is not None:
                                    divisor, unit = ((Decimal(10)**9, "Mrd.") if value >= Decimal(10)**9
                                                     else (Decimal(10)**6, "Mio."))
                                    member["market_cap"] = neu_view.de_number(format(value/divisor, ".2f"), min_decimals=2) + " " + unit + " EUR"
                                    member["market_cap_as_of"] = position.market_cap_as_of
                        return members

                    entries = []
                    color_slot = 0
                    for group in groups:
                        if group.name != UNCLASSIFIED:
                            color_slot += 1
                        slot = None if group.name == UNCLASSIFIED else min(color_slot, 26) if dim == "land" else color_slot
                        entry = {"label": group.name, "slot": slot,
                                 "percent": percent_text(group.ratio),
                                 "bar": (max(group.ratio, RationalAmount(0)) * RationalAmount(100)).display(2),
                                 "amount": neu_view.money(_cent_rational_view(weighting.dimensions[0].total * group.ratio, "EUR")),
                                 "calculated": 0, "isin": None, "url": None}
                        if dim == "region":
                            entry["countries"] = [{"name": country.name, "percent": percent_text(country.ratio),
                                                   "members": member_views(country.positions, country.name == UNCLASSIFIED)}
                                                  for country in group.countries]
                            entry["count"] = len(group.countries)
                            entry["position_count"] = sum(len(country.positions) for country in group.countries)
                        else:
                            entry["members"] = member_views(group.positions, group.name == UNCLASSIFIED)
                            entry["count"] = len(group.positions)
                        entries.append(entry)
                    chart = [(group.ratio, entry) for group, entry in zip(groups, entries)]
                    if dim == "land":
                        remainder = sum((ratio for ratio, entry in chart if entry["slot"] == 26), RationalAmount(0))
                        chart = [(ratio, entry) for ratio, entry in chart if entry["slot"] != 26]
                        if remainder.numerator:
                            chart.append((remainder, {"slot": 26, "label": "Sonstige Länder", "percent": percent_text(remainder),
                                                      "amount": neu_view.money(_cent_rational_view(weighting.dimensions[0].total * remainder, "EUR"))}))
                    segments = [{**geometry, "slot": entry["slot"], "label": entry["label"], "percent": entry["percent"], "amount": entry["amount"]}
                                for geometry, (_, entry) in zip(neu_view.donut_segments([ratio for ratio, _ in chart]), chart)
                                if geometry is not None]
                    further[dim] = {"key": dim, "title": {"branche": "Nach Branche", "sektor": "Nach Sektor", "region": "Nach Region", "land": "Nach Land", "groesse": "Nach Unternehmensgröße"}[dim], "entries": entries,
                                         "segments": segments, "total": sections[0]["total"], "calculated": 0,
                                         "as_of": result.get("data_as_of")}
            except (OSError, ValueError, KeyError, TypeError, ApplicationError) as failure:
                if xray_load:
                    xray_error = f"Fonds konnten nicht aufgelöst werden, sie zählen hier als eine Position: {failure}"
                    asset_section = sections[0]
                if dim in look_dims:
                    title = look_dims[dim]
                    error = error or f"{title} konnte nicht geladen werden: {failure}"
                    further[dim] = {"key": dim, "title": title, "entries": (), "segments": ()}
        dim = dim if dim in further else "klasse"
        dims = (("klasse", "Anlageklasse"), ("depot", "Depot"), ("waehrung", "Kurswährung"), ("sektor", "Sektor"),
                ("branche", "Branche"), ("region", "Region"), ("land", "Land"), ("groesse", "Unternehmensgröße"))
        link = ANALYSIS_LINKS.get(tab)
        response = app.make_response(render_template(
            "neu/analyse.html", overview=overview, xray_on=xray_on, xray_error=xray_error, xray_pending=xray_on and not xray_load, look_dims=look_dims, tab=tab, tabs=ANALYSIS_TABS, sections=sections, summary=summary, unvalued=unvalued,
            dim=dim, dims=tuple((key, label, True) for key, label in dims),
            asset_section=asset_section, further_section=further.get(dim),
            query=query, as_of_text=neu_view.german_date(as_of), as_of_input=as_of.strftime("%d.%m.%Y"),
            is_today=as_of == today, step=step, steps=STEPS, depots=depots, selected_depot=requested_depot, error=error,
            tab_link=(url_for(link[0]), link[1]) if link else None, data_revision=data_revision,
            returns=returns_view, perf_map=map_view, rp="q" if request.args.get("rp") == "q" else "m",
            returns_table=returns_table, concentration=concentration_view, class_corr=class_corr, corr=corr_view, corr_years=corr_years, watch=watch_view, watch_plan=watch_plan, watch_on=watch_on, ist=check_view, schema=scheme_view, sim=plan_view, netto=net_view, fees=fees_view, include_sold=include_sold, capital=capital_view, tax=tax_view, trades=trades_view, forecast=forecast_view,
            manual_ok=request.args.get("manual_ok"), manual_error=request.args.get("manual_error"), message_area=request.args.get("bereich", ""),
            cp="j" if request.args.get("cp") == "j" else "m",
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            prices_url=url_for("neu_fetch_api_prices"),
            nav=neu_view.NEU_NAV, active="neu_analysis_page", branch=branch, commit=commit, profile=profile))
        if xray_choice is not None:
            # Reine Anzeigeauswahl je Gerät; übersteht im Gegensatz zur Sitzung einen Neustart des Servers.
            response.set_cookie("v10_xray", xray_choice, max_age=365 * 86400, httponly=True, samesite="Lax", secure=request.is_secure)
        if watch_choice is not None:
            response.set_cookie(WATCH_COOKIE, watch_choice, max_age=365 * 86400, httponly=True, samesite="Lax", secure=request.is_secure)
        return response

    def background_pending() -> int:
        """Hintergrunddienst (docs/Hintergrunddienst.md): offene Vorschauen des Ordnerlaufs; ohne Dienst 0."""
        if background is None:
            return 0
        try:
            return background.get_background_status(1).pending_review
        except (ApplicationError, OSError, ValueError):
            return 0

    BACKGROUND_NOTICES = {
        "gespeichert": "Einstellungen gespeichert. Sie gelten ab dem nächsten Takt (spätestens nach 30 Sekunden).",
        "ordner": "Ordnerlauf angestoßen. Das Ergebnis erscheint gleich unter „Letzte Läufe“.",
        "kurse": "Kursabruf angestoßen. Das Ergebnis erscheint gleich unter „Letzte Läufe“.",
    }

    def render_background_page(error: str | None = None, entered: dict | None = None, http_status: int = 200):
        """Läufe, Ordnerimporte und Einstellungen des Hintergrunddienstes. Übernommen wird nur in der Importprüfung."""
        status, settings = None, None
        if background is not None:
            try:
                status = background.get_background_status(30)
                settings = background.get_background_settings()
            except (ApplicationError, OSError, ValueError) as failure:
                error = error or getattr(failure, "message", None) or str(failure)
        if settings is not None and entered is None:
            entered = {"folders": "\n".join(settings.folders), "folder_minutes": settings.folder_minutes,
                       "prices_enabled": settings.prices_enabled, "price_minutes": settings.price_minutes,
                       "history_enabled": settings.history_enabled, "revision": settings.revision}
        return render_template("neu/hintergrund.html", status=status, settings=settings, entered=entered, error=error,
                               notice=BACKGROUND_NOTICES.get(request.args.get("hinweis", "")),
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
                               opened_run=(request.args.get("lauf", ""), request.args.get("auftrag", "")),
                               outcome_text=neu_view.BACKGROUND_OUTCOME, task_text=neu_view.BACKGROUND_TASK,
                               state_text=neu_view.BACKGROUND_JOB_STATE,
                               nav=neu_view.NEU_NAV, active="neu_background_page", branch=branch, commit=commit,
                               profile=profile), http_status

    @app.get("/neu/hintergrund")
    def neu_background_page():
        return render_background_page()

    @app.get("/neu/hintergrund/lauf-details")
    def neu_background_run_details():
        """Tabelle eines Laufs, erst beim Aufklappen geladen (V10-375)."""
        if background is None:
            abort(404)
        return render_template("neu/_lauf_details.html",
                               details=background.get_background_run_details(request.args.get("lauf", ""), request.args.get("auftrag", "")))

    @app.get("/neu/einstellungen")
    def neu_design_settings():
        return render_template("neu/einstellungen.html", nav=neu_view.NEU_NAV, active="neu_design_settings",
                               branch=branch, commit=commit, profile=profile)

    from portman_v10.web.portfolio_check import register_portfolio_check
    from portman_v10.web.security_page import register_security_page
    from portman_v10.web.security_details import register_security_details

    register_security_details(app, workflow, all_pages=all_pages)
    security_returns_view = register_security_page(
        app, workflow, state=neu_request_state, all_pages=all_pages, euro=plain_euro, percent=percent_points, number=parse_german_decimal,
        shares=share_count, holdings=neu_holdings_view, account_names=lambda: account_names(), class_labels=ASSET_CLASS_LABELS,
        kind_labels=KIND_LABELS, logo=lambda isin: url_for("instrument_logo", isin=normalize_isin(isin)) if normalize_isin(isin) else None,
        chrome=lambda: {"nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
                        "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})
    from portman_v10.web.stored_prices import register_stored_prices

    register_stored_prices(app, workflow, chrome=lambda: {
        "nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
        "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})
    from portman_v10.web.rebalancing import register_rebalancing
    rebalancing_view = register_rebalancing(app, workflow, euro=plain_euro, percent=percent_points, number=parse_german_decimal,
                                            count=share_count, class_labels=ASSET_CLASS_LABELS)
    from portman_v10.web.watchlist import COOKIE as WATCH_COOKIE, SWITCH_TABS, register_watchlist
    from portman_v10.application.watchlist import PLAN_DEPOT, plan_weighting
    watchlist_view, watch_plan_view = register_watchlist(app, workflow, euro=plain_euro, percent=percent_points, number=parse_german_decimal,
                                                         class_labels=ASSET_CLASS_LABELS)
    from portman_v10.web.target_scheme import register_target_scheme
    target_scheme_view = register_target_scheme(app, workflow, euro=plain_euro, percent=percent_points, number=parse_german_decimal,
                                                class_labels=ASSET_CLASS_LABELS)
    portfolio_check_view = register_portfolio_check(
        app, workflow, state=neu_request_state, all_pages=all_pages, euro=plain_euro, percent=percent_points, number=parse_german_decimal,
        shares=share_count, account_names=lambda: account_names(), class_labels=ASSET_CLASS_LABELS)

    from portman_v10.web.everyday import register_everyday
    everyday_view = register_everyday(app, workflow, all_pages=all_pages, euro=plain_euro, number=parse_german_decimal, class_labels=ASSET_CLASS_LABELS,
                                      course_server_url=course_server_url)

    from portman_v10.web.server_sync import register_server_sync
    register_server_sync(app, server_sync, sync_receiver, chrome=lambda: {
        "nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
        "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})
    from portman_v10.web.card_settlement import register_card_settlement
    register_card_settlement(app, workflow, euro=plain_euro,
                             chrome=lambda: {"nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
                                             "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})
    from portman_v10.web.household import register_household
    register_household(app, workflow, all_pages=all_pages, euro=plain_euro, number=parse_german_decimal,
                       chrome=lambda: {"nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
                                       "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})

    from portman_v10.web.easy_import import register_easy_import
    register_opening_history(app, workflow, all_accounts=all_accounts, chrome=lambda: {
        "nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
        "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})
    register_easy_import(app, workflow, read_upload=read_pdf, all_accounts=all_accounts, rules=SimpleNamespace(
        auto_actions=_auto_actions, bulk_links=_bulk_links, resolved=_resolved, link_targets=_link_targets,
        account_label=_account_label, no_decision=NO_DECISION_STATUSES),
        chrome=lambda: {"nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile,
                        "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))})

    @app.post("/neu/hintergrund/einstellungen")
    def neu_background_settings_save():
        if background is None:
            abort(404)
        entered = {"folders": request.form.get("folders", ""), "folder_minutes": request.form.get("folder_minutes", ""),
                   "prices_enabled": request.form.get("prices_enabled") == "1",
                   "price_minutes": request.form.get("price_minutes", ""), "revision": request.form.get("revision", ""),
                    "history_enabled": (request.form.get("history_enabled") == "1"
                                        if request.form.get("history_settings_present") else background.get_background_settings().history_enabled)}
        try:
            folder_minutes, price_minutes = int(entered["folder_minutes"]), int(entered["price_minutes"])
        except ValueError:
            return render_background_page("Intervalle bitte als ganze Minuten angeben.", entered, 400)
        try:
            background.save_background_settings(BackgroundSettingsInput(
                tuple(line for line in entered["folders"].splitlines() if line.strip()), folder_minutes,
                entered["prices_enabled"], price_minutes, entered["revision"], entered["history_enabled"]))
        except ApplicationError as failure:
            return render_background_page(failure.message, entered, 409 if failure.code == ErrorCode.STALE_REVISION else 400)
        return redirect(url_for("neu_background_page", hinweis="gespeichert"))

    @app.post("/neu/hintergrund/lauf")
    def neu_background_run():
        if background is None:
            abort(404)
        task = request.form.get("task", "")
        try:
            background.request_background_run(task)
        except ApplicationError as failure:
            return render_background_page(failure.message, None, 400)
        return redirect(url_for("neu_background_page", hinweis=task))

    def cash_terms_from_form(account_id: str) -> CashTerms:
        """Felder zins_, beginn_ und ende_<Konto>; ValueError bei ungültiger Eingabe."""
        def day(value):
            try:
                return date.fromisoformat(value) if value else None
            except ValueError:
                raise ValueError("Ungültiges Datum.") from None
        rate, start, end = (request.form.get(f"{field}_{account_id}", "").strip() for field in ("zins", "beginn", "ende"))
        return CashTerms(parse_german_decimal(rate) if rate else None, day(start), day(end))

    @app.post("/neu/cash-konditionen")
    def neu_cash_terms_save():
        """V10-363: Zinssatz und Laufzeit der Konten in der Kachel „Cash“ speichern."""
        problem = None
        try:
            values = {account_id: cash_terms_from_form(account_id) for account_id in dict.fromkeys(request.form.getlist("konto"))}
            workflow.save_cash_terms(values)
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        flash(problem or "Zinssatz und Laufzeit gespeichert.", "cash-fehler" if problem else "cash-ok")
        pairs = parse_qsl(request.form.get("query", ""), keep_blank_values=True)
        return redirect(url_for("neu_dashboard_page") + ("?" + urlencode(pairs) if pairs else "") + "#db-cash", code=303)

    def cash_terms_view(terms, as_of: date) -> dict:
        left = terms.days_left(as_of)
        hint = None
        if left is not None:
            hint = f"noch {left} Tag{'e' if left != 1 else ''}" if left > 0 else "heute fällig" if left == 0 else "abgelaufen"
            if terms.start is not None and terms.start > as_of:
                hint = f"ab {terms.start:%d.%m.%Y}"
        return {"rate": neu_view.de_number(format(terms.rate, "f"), min_decimals=2) if terms.rate is not None else None,
                "start": terms.start.isoformat() if terms.start else "", "end": terms.end.isoformat() if terms.end else "",
                "until": terms.end.strftime("%d.%m.%Y") if terms.end else None, "since": terms.start.strftime("%d.%m.%Y") if terms.start else None,
                "hint": hint, "expired": left is not None and left < 0}

    def dashboard_cash_view(as_of: date) -> dict:
        """Kachel „Cash“ (V10-362); Werte nur aus get_dashboard_cash."""
        try:
            tile = workflow.get_dashboard_cash(as_of)
        except ApplicationError as failure:
            return {"error": failure.message, "rows": ()}

        def amount(value, currency="EUR"):
            view = neu_view.money(_cent_rational_view(value, currency)) if value is not None else None
            symbol = "€" if currency == "EUR" else currency
            return f"{view['text'].removeprefix('≈').strip()} {symbol}" if view else "–"

        def percent(value):
            view = neu_view.percent_view(value)
            return f"{view['text'].lstrip('+')} %" if view else "–"
        return {
            "error": None, "selected": tile.selected,
            "other_currency": any(row.currency != "EUR" for row in tile.rows),
            "total": amount(tile.total), "total_share": percent(tile.total_share),
            "total_expected": amount(tile.total_expected), "total_expected_month": amount(tile.total_expected_month),
            "expected_partial": tile.total_expected is not None and any(row.expected is None and row.currency == "EUR" for row in tile.rows),
            "rows": [{"name": row.name, "institution": row.institution, "currency": row.currency or "", "balance": amount(row.balance, row.currency),
                      "expected_month": amount(row.expected_month, row.currency),
                      "share": percent(row.share), "account_id": row.account_id, "expected": amount(row.expected, row.currency),
                      "terms": cash_terms_view(row.terms, as_of),
                      "share_part": f"{min(100, max(0, row.share.numerator * 100 / row.share.denominator)):.2f}" if row.share is not None else None,
                      "url": url_for("account_detail", account_id=row.account_id)} for row in tile.rows]}

    DASHBOARD_LIST_ROWS = 24  # Aktivitäten und Top Mover: füllen die Höhe der Kachel Rendite, der Rest ist scrollbar

    def dashboard_overview(as_of, step, requested_depot, depots, weighting, masters):
        """Kompakte Stichtagsansichten aus den bestehenden Kernwerten."""
        from portman_v10.application.depot_totals import holdings_totals

        scoped = [depot for depot in depots if not requested_depot or depot.account_id == requested_depot]
        names = {depot.account_id: depot.name for depot in scoped}
        banks = {depot.account_id: depot.institution for depot in scoped}
        allocation = {"klasse": [], "depot": []}
        movers, activities, unbooked, pending = [], [], [], []
        overview = {"allocation": allocation, "winners": [], "losers": [], "activities": [], "day": None, "day_movers": [],
                    "missing_movers": 0, "unvalued": 0, "error": None}
        if weighting is None:
            return overview

        def security(instrument_id):
            master = masters.get(instrument_id)
            isin = normalize_isin(master.isin) if master else None
            return {"name": master.name if master else "Wertpapier",
                    "logo": url_for("instrument_logo", isin=isin) if isin else None,
                    "url": url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, instrument_id))}

        try:
            holdings = cached_depot_holdings(as_of, (requested_depot,) if requested_depot else (), False, False)
            by_depot, by_instrument = {}, {}
            for item in holdings.items:
                by_depot.setdefault(item.account_id, []).append(item)
                by_instrument.setdefault(item.instrument_id, []).append(item)
            for dimension in weighting.dimensions:
                if dimension.key not in allocation:
                    continue
                overview["unvalued"] = max(overview["unvalued"], len(dimension.unvalued_instrument_ids))
                for group in dimension.groups:
                    portfolio = dimension.key == "depot"
                    performance = None
                    if portfolio:
                        totals = holdings_totals(tuple(by_depot.get(group.key, ())))
                        performance = next((item.ratio for item in totals["returns_with_calculated"]
                                            if item.currency == weighting.currency), None)
                    allocation[dimension.key].append({
                        "name": names.get(group.key, "Depot") if portfolio else ASSET_CLASS_LABELS.get(group.key, group.key),
                        "institution": banks.get(group.key) if portfolio else None,
                        "amount": neu_view.money(_cent_rational_view(group.amount, weighting.currency)),
                        "ratio": neu_view.percent_view(group.ratio),
                        "performance": neu_view.percent_view(performance),
                        "partial": portfolio and performance is not None and any(
                            getattr(item.valuation, "uncovered_quantity", None) is not None for item in by_depot.get(group.key, ())),
                        "url": url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, group.key)) if portfolio else None})
            for item in holdings.combined:
                value = item.valuation
                if value is None or value.return_ratio is None or value.gain_loss is None or value.currency != weighting.currency:
                    overview["missing_movers"] += 1
                    continue
                movers.append((value.return_ratio, {**security(item.instrument_id),
                    "amount": neu_view.money(_cent_rational_view(value.market_value, value.currency)),
                    "gain": neu_view.money(_cent_rational_view(value.gain_loss, value.currency, signed=True), signed=True),
                    "ratio": neu_view.percent_view(value.return_ratio),
                    "partial": getattr(value, "uncovered_quantity", None) is not None,
                    "estimated": getattr(value, "purchase_source", None) in {"report", "mixed"}}))
            overview["day"] = day_change_view(holdings.items)
            day_movers = []
            for item in holdings.combined:
                change = day_change_view(by_instrument.get(item.instrument_id, ()))
                if change["gain"] and change["ratio"]:
                    day_movers.append((abs(float(change["ratio"]["sort"])), {**security(item.instrument_id), **change}))
            day_movers.sort(key=lambda entry: entry[0], reverse=True)  # größte Bewegung zuerst, gleich welche Richtung
            overview["day_movers"] = [row for _size, row in day_movers][:DASHBOARD_LIST_ROWS]
            movers.sort(key=lambda entry: entry[0], reverse=True)
            overview["winners"] = [row for ratio, row in movers if RationalAmount(0) < ratio][:DASHBOARD_LIST_ROWS]
            overview["losers"] = [row for ratio, row in reversed(movers) if ratio < RationalAmount(0)][:DASHBOARD_LIST_ROWS]
            for depot in scoped:
                page = workflow.list_depot_activities(depot.account_id, limit=DASHBOARD_LIST_ROWS, as_of=as_of)
                activities.extend(page.items)
                pending.extend(getattr(workflow, "list_pending_purchases", lambda *_args: ())(depot.account_id, as_of))
                unbooked.extend(getattr(workflow, "list_unbooked_stock_changes", lambda *_args: ())(depot.account_id, as_of))
            unique = {item.event_id: item for item in activities}
            recent = sorted(unique.values(), key=lambda item: (item.booking_date, item.event_id), reverse=True)[:DASHBOARD_LIST_ROWS]
            rows = []
            for item in recent:
                view = activity_view(item, lambda account_id: names.get(account_id))
                rows.append((item.booking_date, {**security(item.instrument_id), "kind": view["kind"],
                    "date": neu_view.german_date(item.booking_date), "amount": neu_view.money(view["amount"]),
                    "url": url_for("transaction_detail", event_id=item.event_id)}))
            for item in pending:  # V10-475: Abrechnung liegt vor, die Belastung ist noch nicht gebucht
                rows.append((item.trade_date, {**security(item.instrument_id), "kind": "Kauf laut Abrechnung",
                    "date": neu_view.german_date(item.trade_date), "amount": neu_view.money(_money_view(item.amount, item.currency)),
                    "title": "Die Bank hat den Kauf noch nicht gebucht. Der Betrag stammt aus der Abrechnung."}))
            for change in unbooked:  # V10-474: steht schon im Depotbestand, die Bank hat die Buchung noch nicht geliefert
                outflow = change.quantity.text.startswith("-")
                rows.append((change.as_of, {**security(change.instrument_id), "kind": "Abgang laut Bank" if outflow else "Zugang laut Bank",
                    "date": neu_view.german_date(change.as_of), "amount": None,
                    "quantity": ("" if outflow else "+") + neu_view.quantity_text(change.quantity.text)}))
            rows.sort(key=lambda entry: entry[0], reverse=True)
            overview["activities"] = [row for _day, row in rows][:DASHBOARD_LIST_ROWS]
        except ApplicationError as failure:
            overview["error"] = failure.message
        return overview

    DASHBOARD_PERIODS = (("today", "Heute"), ("1w", "1 Woche"), ("1m", "1 Monat"),
                         ("3m", "3 Monate"), ("6m", "6 Monate"), ("1y", "1 Jahr"),
                         ("3y", "3 Jahre"), ("5y", "5 Jahre"), ("mtd", "MTD"),
                         ("ytd", "YTD"), ("all", "Seit Kauf"), ("custom", "Benutzerdefiniert"))

    def pending_purchase_views(holdings):
        """V10-475: Käufe laut Abrechnung, deren Belastung noch nicht gebucht ist, je Position der Bestandsliste."""
        return tuple({"date": neu_view.german_date(item.trade_date), "quantity": neu_view.quantity_text(item.quantity.text),
                      "amount": neu_view.money(_money_view(ExactValue(item.amount.text.removeprefix("-")), item.currency)),
                      "included": item.included, "document_url": url_for("open_document", document_id=item.document_id)}
                     for holding in holdings for item in getattr(holding, "pending_purchases", ()))

    def dashboard_period_start(period, as_of):
        if period == "today":
            return as_of
        if period == "1w":
            return as_of - timedelta(days=6)
        if period == "mtd":
            return as_of.replace(day=1)
        if period == "ytd":
            return as_of.replace(month=1, day=1)
        if period in {"1m", "3m", "6m", "1y", "3y", "5y"}:
            amount = int(period[:-1])
            return shift(as_of, "month" if period.endswith("m") else "year", -amount) + timedelta(days=1)
        return None

    COMPARE_LIMIT = 4  # so viele geprüfte Linienfarben gibt es neben der Hauptreihe
    COMPARE_PATTERN = re.compile(r"([1-4])\.(index:[a-z0-9_]{1,80}|wertpapier:[A-Z0-9]{12}|depot:[A-Za-z0-9_-]{1,80})")

    def comparison_picks() -> tuple[tuple[int, str], ...]:
        """Gewählte Vergleiche aus der Adresse: „<Farbplatz>.<Art>:<Kennung>“. Der Platz bleibt beim Entfernen anderer."""
        picks: dict[int, str] = {}
        for value in request.args.getlist("vergleich"):
            match = COMPARE_PATTERN.fullmatch(value)
            if match and int(match.group(1)) not in picks and match.group(2) not in picks.values():
                picks[int(match.group(1))] = match.group(2)
        return tuple(sorted(picks.items()))

    def comparison_series(picks, cumulative, as_of, period_start, mode, include_income, depots):
        """(Platz, Vergleichsreihe, wird noch berechnet) je Auswahl; Rechnung in application/comparison.py bzw. im Kern."""
        from portman_v10.application.comparison import ComparisonSeries, series_from_cumulative
        days = tuple(day for day, _ratio in cumulative.points)
        names = {depot.account_id: depot.name for depot in depots}
        field = ("simple" if mode == "rendite" else "cumulative") + ("" if include_income else "_without_income")
        found = []
        for slot, key in picks:
            kind, _separator, identifier = key.partition(":")
            if kind != "depot":
                try:
                    entry = workflow.get_comparison_series(key, days)
                except ApplicationError as failure:
                    entry = ComparisonSeries(key, identifier, error=failure.message)
                found.append((slot, entry, False))
                continue
            name = "Alle Depots" if identifier == "alle" else names.get(identifier)
            if name is None:
                found.append((slot, ComparisonSeries(key, "Depot", error="Depot nicht gefunden."), False))
                continue
            scope = () if identifier == "alle" else (identifier,)
            entry, pending, start = ComparisonSeries(key, name), False, period_start
            for _attempt in range(2):
                job = period_returns_job(as_of, scope, start)
                if not job["done"]:
                    pending = True
                    break
                if job["error"]:
                    entry = ComparisonSeries(key, name, error=job["error"])
                    break
                try:
                    returns = workflow.get_dashboard_returns(as_of, scope, "EUR", **({"date_from": start} if start is not None else {}))
                except ApplicationError as failure:
                    entry = ComparisonSeries(key, name, error=failure.message)
                    break
                own = getattr(returns, field)
                if mode == "rendite" and start is None and own is not None and own.points[0][0] < days[0]:
                    start = days[0]  # einfache Rendite braucht denselben Beginn; ab dort neu berechnen
                    continue
                entry = series_from_cumulative(key, name, own, days)
                break
            found.append((slot, entry, pending))
        return tuple(found)

    def comparison_options_view(picks, base, requested_depot, depots) -> dict:
        """Auswahlliste hinter „+“: Indizes und Wertpapiere vom Datenserver, eigene Depots."""
        chosen = {key for _slot, key in picks}
        slot = next(value for value in range(1, COMPARE_LIMIT + 1) if value not in dict(picks))
        current = [f"{number}.{key}" for number, key in picks]

        def entry(key, name, detail):
            return {"name": name, "detail": detail,
                    "url": url_for("neu_dashboard_page", **base, vergleich=[*current, f"{slot}.{key}"], _anchor="db-perf-card")}
        try:
            options = workflow.list_comparison_options()
            error, short = options.error, options.short_indices
            indices, securities = options.indices, options.securities
        except ApplicationError as failure:
            error, short, indices, securities = failure.message, 0, (), ()
        own = [] if not requested_depot else [("depot:alle", "Alle Depots", "")]
        own += [(f"depot:{depot.account_id}", depot.name, depot.institution or "") for depot in depots
                if depot.account_id != requested_depot]
        return {"short_indices": short, "groups": (
            ("Index", [entry(item.key, item.name, item.detail) for item in indices if item.key not in chosen],
             error or "Keine Indizes verfügbar"),
            ("Wertpapier", [entry(item.key, item.name, item.detail) for item in securities if item.key not in chosen],
             error or "Keine Wertpapiere verfügbar"),
            ("Eigenes Depot", [entry(*item) for item in own if item[0] not in chosen], "Kein weiteres Depot"))}

    def comparison_view(picks, series, base, requested_depot, depots) -> dict:
        current = [f"{slot}.{key}" for slot, key in picks]
        items = []
        for slot, entry, pending in series:
            ratio = neu_view.percent_view(entry.ratio)
            notes = []
            if entry.since is not None:
                notes.append(f"erst ab {(entry.since - timedelta(days=1)).strftime('%d.%m.%Y')}, dort 0 %")
            if entry.until is not None and entry.until != entry.points[-1][0]:
                notes.append(f"Linie bis {(entry.until - timedelta(days=1)).strftime('%d.%m.%Y')}")
            quote_text = None
            if entry.last_value is not None:
                value = neu_view.de_number(f"{entry.last_value:.2f}", min_decimals=2)
                quote_text = f"{value} {entry.unit} · {entry.last_day.strftime('%d.%m.%Y')}"
            items.append({"slot": slot, "name": entry.name, "error": entry.error, "pending": pending,
                          "text": f"{ratio['text']} %" if ratio else "–", "quote": quote_text, "note": ", ".join(notes),
                          "remove_url": url_for("neu_dashboard_page", **base, _anchor="db-perf-card",
                                                vergleich=[value for value in current if not value.startswith(f"{slot}.")])})
        opened = request.args.get("vergleich_auswahl") == "1"
        free = len(picks) < COMPARE_LIMIT
        return {"chips": tuple(items), "free": free, "open": opened and free,
                "options": comparison_options_view(picks, base, requested_depot, depots) if opened and free else None,
                "pending": any(pending for _slot, _entry, pending in series),
                "picker_url": url_for("neu_compare_options", **base, vergleich=current),
                "open_url": url_for("neu_dashboard_page", **base, vergleich=current, vergleich_auswahl=1, _anchor="db-perf-card")}

    @app.get("/neu/vergleich")
    def neu_compare_options():
        """Auswahlliste des Vergleichs als Teilantwort; erst dieser Aufruf fragt den Datenserver."""
        _today, _as_of, _error, _step, depots, requested_depot = neu_request_state()
        picks = comparison_picks()
        if len(picks) >= COMPARE_LIMIT:
            abort(400)
        base = {name: request.args[name] for name in ("date", "step", "performance", "include_income", "period", "value_view",
                                                     "range_from") if name in request.args}
        base["depot"] = requested_depot or None
        return render_template("neu/_performance_compare_options.html",
                               options=comparison_options_view(picks, base, requested_depot, depots))

    @app.get("/neu", strict_slashes=False)  # auch /neu/ (Startadresse des Tray-Symbols)
    def neu_dashboard_page():
        """Dashboard (Nutzerauftrag 9. Dezember 2026, Vorlage des Nutzers): Gewichtung als Ring, Portfoliowert,
        investiertes Kapital (Reiter Kapital, Variante A), Kursgewinn/Dividenden/Realisiert aus der Berechnungsbrücke
        seit dem ersten Bestand, Wertentwicklung und kumulierte zeitgewichtete Rendite. Nur Kernwerte
        (get_portfolio_weighting, get_dashboard_returns); hier nur Beschriftung und Diagrammgeometrie."""
        today, as_of, error, step, depots, requested_depot = neu_request_state()
        compare_picks = comparison_picks()
        compare_args = [f"{slot}.{key}" for slot, key in compare_picks]
        value_view = request.args.get("value_view", "portfolio")
        if value_view not in {"portfolio", "cash", "wealth", "drawdown"}:
            value_view = "portfolio"
        performance_mode = "rendite" if request.args.get("performance") == "rendite" else "ttwror"
        include_income = request.args.getlist("include_income")[-1:] != ["0"]
        period = request.args.get("period", "all")
        if period not in dict(DASHBOARD_PERIODS):
            period = "all"
        try:
            period_start = dashboard_period_start(period, as_of)
        except (ValueError, OverflowError):
            period, period_start = "all", None
            error = error or "Der Zeitraum liegt außerhalb des verfügbaren Datumsbereichs."
        if period_start == date.min:
            period, period_start = "all", None
            error = error or "Der Zeitraum benötigt einen gültigen Anfangsstichtag."
        if period == "custom":
            period_start, date_error = parse_as_of(request.args.get("range_from"), as_of)
            if date_error or not request.args.get("range_from") or period_start > as_of or period_start == date.min:
                error = error or "Der Beginn des benutzerdefinierten Zeitraums muss vor oder am Stichtag liegen."
                period, period_start = "all", None
        move = request.args.get("move")
        if move in {"previous", "next", "today"}:
            target = today if move == "today" else shift(as_of, step, -1 if move == "previous" else 1)
            return redirect(url_for("neu_dashboard_page", date=target.isoformat(), step=step,
                                    depot=requested_depot or None, performance=performance_mode,
                                    include_income=int(include_income), period=period,
                                    range_from=period_start.isoformat() if period == "custom" else None,
                                    value_view=value_view, vergleich=compare_args), code=303)
        depot_ids = (requested_depot,) if requested_depot else ()
        ZERO_RATIONAL = RationalAmount(0)
        head, donut, data_revision, weighting = None, (), None, None
        masters = {}
        profile_totals = None
        try:
            totals = workflow.get_wealth_by_institution(as_of)
            from portman_v10.application.institution_totals import previous_month_end, profile_allocation, profile_change
            allocation = profile_allocation(totals)

            def total_views(values):
                return tuple({"amount": neu_view.money(_cent_money_view(total.amount, total.currency)),
                              "currency": total.currency, "completeness": total.completeness,
                              "unavailable_count": total.unavailable_count, "value_count": total.value_count,
                              "calculated_count": total.calculated_count}
                             for total in values)

            cash_by_bank = []
            for institution in totals.institutions:
                cash_values = institution.cash
                if not cash_values:
                    continue
                eur = next((total for total in cash_values if total.currency == "EUR"), None)
                cash_by_bank.append({"name": institution.institution or "Ohne Bankangabe",
                                     "amount": neu_view.money(_cent_money_view(eur.amount, "EUR")) if eur else None,
                                     "incomplete": eur is not None and eur.unavailable_count > 0,
                                     "other_currency": any(total.currency != "EUR" for total in cash_values)})
            profile_totals = {"wealth": total_views(totals.wealth), "cash": total_views(totals.cash),
                              "cash_by_bank": cash_by_bank, "changes": {},
                              "allocation": {"cash": neu_view.percent_view(allocation.cash_ratio),
                                             "securities": neu_view.percent_view(allocation.securities_ratio),
                                             "incomplete": allocation.incomplete,
                                             "other_currency": allocation.other_currency}}
            data_revision = totals.data_revision
            if since := previous_month_end(as_of):
                earlier = workflow.get_wealth_by_institution(since)
                for key in ("cash", "wealth"):
                    if change := profile_change(since, getattr(earlier, key), getattr(totals, key)):
                        profile_totals["changes"][key] = {
                            "since": f"{since:%d.%m.%Y}", "amount": plain_euro(change.amount, True), "ratio": neu_view.percent_view(change.ratio),
                            "complete": change.complete, "tone": "" if change.amount == ZERO_RATIONAL else
                            "tone-positive" if ZERO_RATIONAL < change.amount else "tone-negative"}
        except ApplicationError as failure:
            error = error or failure.message
        try:
            weighting = workflow.get_portfolio_weighting(as_of, depot_ids, "EUR", neu_view.DONUT_SLOTS)
            masters = {item.instrument_id: item for item in all_pages(workflow.list_instruments)}
        except ApplicationError as failure:
            error = error or failure.message
        if weighting is not None:
            data_revision = weighting.data_revision
            # V10-490: 15 statt 8 Positionen; abgelegt bleibt die vorberechnete Gewichtung mit 8.
            assets = with_slots(weighting.dimensions[0], neu_view.DASHBOARD_DONUT_SLOTS)
            shown = assets.groups[:neu_view.DASHBOARD_DONUT_SLOTS]
            ratios = [entry.ratio for entry in shown] + ([assets.other_ratio] if assets.other_ratio is not None else [])
            segments = []
            for index, geometry in enumerate(neu_view.donut_segments(ratios)):
                if geometry is None:
                    continue
                other = index >= len(shown)
                master = None if other else masters.get(shown[index].key)
                segments.append({**geometry, "slot": None if other else index + 1,
                                 "label": f"Sonstige ({assets.other_count})" if other else (master.name if master else "Wertpapier"),
                                 "amount": neu_view.de_number((assets.other_amount if other else shown[index].amount).display(2), min_decimals=2),
                                 "percent": neu_view.de_number((ratios[index] * RationalAmount(100)).display(2), min_decimals=2)})
            donut = tuple(segments)
            selected = next((depot for depot in depots if depot.account_id == requested_depot), None)
            head = {"title": selected.name if selected else "Alle Depots",
                    "institution": selected.institution if selected else f"{len(depots)} Depots",
                    "classes": weighting.asset_class_count, "holdings": len(assets.groups), "currency": weighting.currency,
                    "value": neu_view.money(_cent_rational_view(assets.total, weighting.currency)),
                    "value_short": neu_view.de_number(assets.total.display(0)) if assets.total is not None else None,
                    "unvalued": len(assets.unvalued_instrument_ids), "total": assets.total}
        job = period_returns_job(as_of, depot_ids, period_start)
        dash = {"pending": not job["done"], "count": job["count"], "total": job["total"], "error": job["error"]}
        if value_view in {"cash", "wealth"}:
            profile_job = profile_history_job(as_of, period_start, value_view)
            dash["profile_pending"] = not profile_job["done"]
            dash["profile_count"], dash["profile_total"] = profile_job["count"], profile_job["total"]
            dash["profile_error"] = profile_job["error"]
            if profile_job["done"] and not profile_job["error"]:
                points = profile_job["result"]
                chart = neu_view.capital_chart([(point.day.strftime("%d.%m.%y"), point.amount, None)
                                                for point in points], width=560, height=300)
                dash["profile_chart"] = {**chart, "hits": tuple(
                    {**hit, "value": neu_view.money(_cent_rational_view(hit["value"], "EUR")),
                     "partial": point.unavailable_count} for hit, point in zip(chart["hits"], points))}
                dash["profile_partial"] = sum(bool(point.unavailable_count) for point in points)
                dash["profile_other_currencies"] = any(point.other_currency for point in points)
        result = None
        compare_series = ()
        if job["done"] and not job["error"] and head is not None:
            # Der Hintergrundauftrag hat die Monatsrechnung im Kern zwischengespeichert; get_dashboard_returns liest sie.
            try:
                result = workflow.get_dashboard_returns(as_of, depot_ids, "EUR", weighting=weighting,
                                                        **({"date_from": period_start} if period_start is not None else {}))
            except ApplicationError as failure:
                dash["error"] = failure.message
        if result is not None:
            dash["data_revision"] = result.data_revision

            def euro(value, signed=False):
                view = neu_view.money(_cent_rational_view(value, result.currency, signed=signed), signed=signed)
                return {**view, "text": view["text"].removeprefix("≈").strip()} if view else None

            def label(start):
                if period_start is not None:
                    return start.strftime("%d.%m.%y")
                return f"{neu_view.MONTH_SHORT[start.month - 1]} {start.year % 100:02d}"
            capital = result.capital
            if capital is not None:
                dash.update({
                    "invested": euro(capital.invested), "unvalued": capital.unvalued_moves,
                    "first": label(capital.months[0].period_start),
                    "first_date": neu_view.german_date(capital.months[0].period_start),
                    "gain_ratio": neu_view.percent_view(result.gain_ratio)})
                points = [(label(m.period_end if period_start is not None else m.period_start), m.value_end, m.invested)
                          for m in capital.months]
                if period_start is not None:
                    opening = capital.months[0].value_start
                    opening_day = capital.months[0].period_start - timedelta(days=1)
                    dash["first_date"] = neu_view.german_date(opening_day)
                    dash["opening_value"] = euro(opening)
                    points.insert(0, (label(opening_day), opening, opening))
                chart = neu_view.capital_chart(points, width=560, height=300)
                dash["chart"] = {**chart, "hits": tuple({**hit, "value": euro(hit["value"]), "invested": euro(hit["invested"])}
                                                        for hit in chart["hits"])}
                if result.bridge_error:
                    error = error or result.bridge_error
                elif result.bridge is not None:
                    parts = {item.category: item for item in result.bridge}

                    def part(name):
                        item = parts.get(name)
                        return {"amount": euro(item.amount, True) if item else None,
                                "tone": "" if not item or item.amount is None or item.amount == ZERO_RATIONAL
                                else "positive" if ZERO_RATIONAL < item.amount else "negative",
                                "incomplete": item is not None and item.completeness != "complete"}
                    dash.update(gains=part("capital_gains"), earnings=part("earnings"),
                                realized=part("realized_capital_gains"))
            if performance_mode == "rendite":
                cumulative = result.simple if include_income else result.simple_without_income
            else:
                cumulative = result.cumulative if include_income else result.cumulative_without_income
            if cumulative is not None:
                perf_points = [(label(day - timedelta(days=1) if period_start is not None else day), ratio)
                               for day, ratio in cumulative.points]
                dash["perf"] = neu_view.percent_area(perf_points, width=560, height=300)
                if compare_picks:
                    compare_series = comparison_series(compare_picks, cumulative, as_of, period_start, performance_mode,
                                                       include_income, depots)
                    drawn = [(slot, entry.name, [ratio for _day, ratio in entry.points])
                             for slot, entry, pending in compare_series if entry.points and not pending]
                    if drawn:
                        dash["perf"] = neu_view.percent_lines(perf_points, drawn, width=560, height=300)
                    base_ratio = neu_view.percent_view(cumulative.ratio)
                    dash["perf"]["base_text"] = f"{base_ratio['text']} %" if base_ratio else "–"
                dash["perf_ratio"] = neu_view.percent_view(cumulative.ratio)
                dash["perf_since"] = label(cumulative.since)
                dash["perf_partial"] = cumulative.partial_count
            if value_view == "drawdown":
                # Immer TTWROR mit Erträgen: nur diese Reihe ist frei von Ein- und Auszahlungen.
                from portman_v10.application.portfolio_analysis import drawdown
                fall = drawdown(result.cumulative)
                if fall is not None:
                    dash["drawdown"] = {
                        "chart": neu_view.percent_area([(label(day - timedelta(days=1) if period_start is not None else day), ratio)
                                                        for day, ratio in fall.points], width=560, height=300),
                        "maximum": neu_view.percent_view(fall.maximum), "current": neu_view.percent_view(fall.current),
                        "none": fall.maximum == ZERO_RATIONAL, "partial": result.cumulative.partial_count,
                        "peak": neu_view.german_date(fall.peak - timedelta(days=1)),
                        "trough": neu_view.german_date(fall.trough - timedelta(days=1)),
                        "recovered": neu_view.german_date(fall.recovered - timedelta(days=1)) if fall.recovered else None}
            from portman_v10.application.portfolio_health import sharpe_ratio
            sharpe = sharpe_ratio(result.cumulative, workflow.get_analysis_settings().risk_free)
            dash["sharpe"] = {
                "ratio": neu_view.de_number(f"{sharpe.ratio:.2f}", min_decimals=2) if sharpe.ratio is not None else None,
                "volatility": neu_view.de_number(f"{sharpe.volatility * 100:.2f}", min_decimals=2) if sharpe.volatility is not None else None,
                "months": sharpe.months, "since": neu_view.german_date(sharpe.since) if sharpe.since else None,
                "until": neu_view.german_date(sharpe.until) if sharpe.until else None,
                "risk_free": format(sharpe.risk_free.normalize(), "f").replace(".", ",")}
            from portman_v10.application.profit_summary import profit_summary
            profit = profit_summary(result.bridge)
            if profit is not None:
                def profit_line(item, deducted=False):
                    amount = ZERO_RATIONAL - item.amount if deducted and item.amount is not None else item.amount
                    return {"amount": euro(amount, True), "complete": item.complete, "ratio": neu_view.percent_view(item.ratio),
                            "tone": "" if amount is None or amount == ZERO_RATIONAL else "positive" if ZERO_RATIONAL < amount else "negative"}
                dash["profit"] = {"since": dash.get("first_date"), **{
                    name: profit_line(getattr(profit, name), name in {"fees", "taxes"})
                    for name in ("capital_gains", "realized", "dividends", "interest", "gain", "fees", "taxes", "net")}}
            metrics = result.metrics
            if metrics is not None:
                # Kachel Rendite (Nutzerauftrag 20.12.2026): IZF, TTWR und Wertzuwachs je Jahr rechnet der Kern.
                dash["metrics"] = {
                    "since": neu_view.german_date(metrics.since), "until": neu_view.german_date(metrics.until),
                    "start_value": euro(metrics.start_value), "end_value": euro(metrics.end_value),
                    "net_flow": euro(metrics.net_flow, True), "gain": euro(metrics.gain, True),
                    "gain_tone": "" if metrics.gain is None or metrics.gain == ZERO_RATIONAL
                    else "positive" if ZERO_RATIONAL < metrics.gain else "negative",
                    "irr": neu_view.percent_view(metrics.irr), "irr_note": metrics.irr_note,
                    "ttwr": neu_view.percent_view(metrics.ttwr), "ttwr_annual": neu_view.percent_view(metrics.ttwr_annual),
                    "years": tuple({"year": item.year, "ttwr": neu_view.percent_view(item.ttwr),
                                    "partial": item.ttwr_status == "partial", "change": euro(item.change, True),
                                    "tone": "" if item.change is None or item.change == ZERO_RATIONAL
                                    else "positive" if ZERO_RATIONAL < item.change else "negative"}
                                   for item in reversed(metrics.years) if item.year >= RETURNS_FIRST_YEAR)}
        compare_base = dict(date=as_of.isoformat(), step=step, depot=requested_depot or None, performance=performance_mode,
                            include_income=int(include_income), period=period, value_view=value_view,
                            range_from=period_start.isoformat() if period == "custom" else None)
        compare = comparison_view(compare_picks, compare_series, compare_base, requested_depot, depots)
        return render_template(
            "neu/dashboard.html", background_pending=background_pending(), compare=compare, compare_args=compare_args,
            head=head, donut=donut, dash=dash, error=error,
            profile_totals=profile_totals, performance_mode=performance_mode, include_income=include_income,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)), query_text=request.query_string.decode("utf-8", "replace"),
            periods=DASHBOARD_PERIODS, period=period, period_start=period_start, as_of=as_of,
            value_view=value_view,
            value_tabs=tuple((key, title, url_for("neu_dashboard_page", date=as_of.isoformat(), step=step,
                                                  depot=requested_depot or None, performance=performance_mode,
                                                  include_income=int(include_income), period=period,
                                                  range_from=period_start.isoformat() if period == "custom" else None,
                                                  value_view=key, vergleich=compare_args, _anchor="db-value-card"))
                             for key, title in (("portfolio", "Depot"), ("cash", "Cash-Bestand"),
                                                ("wealth", "Gesamtvermögen"), ("drawdown", "Max. Drawdown"))),
            range_daily=period_start is not None and (as_of - period_start).days < 31,
            overview=dashboard_overview(as_of, step, requested_depot, depots, weighting, masters),
            cash=dashboard_cash_view(as_of),
            allocation_url=url_for("neu_analysis_page", tab="gewichtung", dim="klasse", date=as_of.isoformat(),
                                   depot=requested_depot or None, step=step),
            activities_url=url_for("transactions_page", account=requested_depot or None, to=as_of.isoformat()),
            as_of_text=neu_view.german_date(as_of), as_of_input=as_of.strftime("%d.%m.%Y"), step=step, steps=STEPS,
            is_today=as_of == today, depots=depots,
            selected_depot=requested_depot, data_revision=dash.get("data_revision", data_revision),
            analysis_url=url_for("neu_analysis_page", tab="kapital", date=as_of.strftime("%d.%m.%Y"),
                                 depot=requested_depot or None),
            returns_url=url_for("neu_analysis_page", tab="rendite", date=as_of.strftime("%d.%m.%Y"),
                                depot=requested_depot or None),
            nav=neu_view.NEU_NAV, active="neu_dashboard_page", branch=branch, commit=commit, profile=profile)

    @app.get("/neu/bestand/position")
    def neu_position_detail():
        """Detailbereich einer Position als htmx-Teilantwort; ohne htmx Umleitung auf die Seite mit ?pos=."""
        _today, as_of, error, step, _depots, requested_depot = neu_request_state()
        instrument_id = request.args.get("instrument", "")
        if htmx_target() != "detail-pane":
            return redirect(url_for("neu_depot_holdings_page", **neu_page_args(as_of, step, requested_depot, instrument_id)))
        detail = neu_position_view(as_of, step, requested_depot, instrument_id,
                                   neu_holdings_view(as_of, step, requested_depot)) if instrument_id else None
        if detail is None:
            error = error or "Diese Position ist am Stichtag nicht im Bestand."
        response = make_response(render_template("neu/_position_detail.html", detail=detail, pane_error=error,
                                                 as_of_input=as_of.strftime("%d.%m.%Y"), selected_depot=requested_depot))
        response.headers["HX-Push-Url"] = url_for("neu_depot_holdings_page",
                                                  **neu_page_args(as_of, step, requested_depot, instrument_id if detail else ""))
        return response

    @app.get("/accounts")
    def accounts_page():
        move = request.args.get("move")
        if move in {"previous", "next", "today"}:
            as_of, _error = parse_as_of(request.args.get("date"), date.today())
            step = request.args.get("step") if request.args.get("step") in dict(STEPS) else "month"
            target = date.today() if move == "today" else shift(as_of, step, -1 if move == "previous" else 1)
            return redirect(url_for("accounts_page", date=target.isoformat(), step=step))
        saved = None
        saved_id = request.args.get("saved")
        if saved_id:
            try:
                saved = workflow.get_account(saved_id).name
            except ApplicationError:
                saved = None
        return render_accounts(saved=saved, deleted=request.args.get("deleted") or None, open_id=saved_id if saved else None)

    @app.get("/accounts/<account_id>")
    def account_detail(account_id: str):
        return render_account_detail(account_id)

    def delivery_context(account):
        """V10-209: Lieferungsliste eines Depots; nur über den Anwendungsadapter."""
        if account.kind != "position" or not hasattr(workflow, "record_security_delivery"):
            return {}
        accounts = {item.account_id: item.name for item in all_accounts()}
        instruments = {item.instrument_id: item.name for item in all_pages(workflow.list_instruments)}
        try:
            revision = workflow.get_overview(date.today(), (account.account_id,)).data_revision
            deliveries = workflow.list_security_deliveries(account.account_id)
        except ApplicationError:
            return {}  # z. B. veralteter Bestandsindex: die Depotseite meldet das bereits; keine Rücknahmeknöpfe ohne Datenstand
        legs = workflow.list_transfer_legs(account.account_id) if hasattr(workflow, "list_transfer_legs") else ()
        leg_rows = [{"date": leg.transfer_date.isoformat(), "direction": "Eingang" if leg.direction == "inbound" else "Ausgang",
                     "isin": leg.isin, "quantity": leg.quantity.text, "counterpart": leg.counterpart_depot,
                     "reference": leg.reference, "paired": bool(leg.delivery_id), "note": leg.status_note} for leg in legs]
        return {
            "transfer_legs": leg_rows, "transfer_legs_open": sum(1 for row in leg_rows if not row["paired"]),
            "transfer_window": TRANSFER_PAIR_WINDOW_DAYS,
            "delivery_revision": revision,
            "deliveries": delivery_rows(deliveries, account.account_id, accounts, instruments),
            "delivered": request.args.get("delivered") if request.method == "GET" else None,
        }

    def cash_booking_context(account):
        """Nutzerauftrag 21.12.2026: manuelle Geldbuchungen eines Geldkontos; nur über den Anwendungsadapter."""
        if account.kind != "cash" or not hasattr(workflow, "record_manual_cash_booking"):
            return {}
        try:
            revision = workflow.get_overview(date.today(), (account.account_id,)).data_revision
            bookings = workflow.list_manual_cash_bookings(account.account_id)
        except ApplicationError:
            return {}
        return {"cash_booking_revision": revision, "cash_bookings": cash_booking_rows(bookings),
                "cash_booked": request.args.get("cash_booked") if request.method == "GET" else None}

    def render_cash_booking_form(account_id: str, *, action_error=None, values=None, status=200):
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        if account.kind != "cash":
            abort(404, description="Geldbuchungen nur für Geldkonten")
        form = {key: "" for key in CASH_BOOKING_FIELDS} | {"effective_date": date.today().isoformat()} | dict(values or {})
        form["booking_id"] = form.get("booking_id") or secrets.token_hex(16)  # Wiederholungsschutz für dieses Formular
        try:
            revision = workflow.get_overview(date.today(), (account_id,)).data_revision
        except ApplicationError as error:
            revision, action_error, status = "", action_error or f"Datenstand nicht lesbar: {error.message}", 409
        return render_template(
            "cash_booking.html", account=account, booking=form, directions=tuple(CASH_DIRECTION_LABELS.items()),
            booking_revision=revision, action_error=action_error,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch, commit=commit, profile=profile), status

    @app.get("/accounts/<account_id>/cash-bookings/new")
    def new_cash_booking(account_id: str):
        return render_cash_booking_form(account_id)

    @app.post("/accounts/<account_id>/cash-bookings")
    def record_cash_booking(account_id: str):
        """Erneutes Absenden derselben Formularkennung bucht nicht doppelt."""
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        entered = {key: request.form.get(key, "") for key in CASH_BOOKING_FIELDS}
        booking_id = entered["booking_id"].strip()
        if booking_id and any(item.booking_id == booking_id for item in workflow.list_manual_cash_bookings(account.account_id)):
            return redirect(url_for("account_detail", account_id=account_id, cash_booked=booking_id) + "#cash-bookings", code=303)
        try:
            expected = int(request.form.get("expected_data_revision", ""))
            saved = workflow.record_manual_cash_booking(cash_booking_input_from_form(request.form, account, expected))
        except (ValueError, OpeningFormError) as error:
            return render_cash_booking_form(account_id, action_error=f"Geldbuchung nicht gespeichert: {error}",
                                            values=entered, status=400)
        except ApplicationError as error:
            message = ("Daten wurden inzwischen geändert; bitte Eingaben prüfen und erneut speichern."
                       if error.code == ErrorCode.STALE_REVISION else error.message)
            return render_cash_booking_form(account_id, action_error=f"Geldbuchung nicht gespeichert: {message}",
                                            values=entered, status=409 if error.code == ErrorCode.STALE_REVISION else 400)
        return redirect(url_for("account_detail", account_id=account_id, cash_booked=saved.booking_id) + "#cash-bookings",
                        code=303)

    @app.post("/accounts/<account_id>/cash-bookings/<booking_id>/delete")
    def delete_cash_booking(account_id: str, booking_id: str):
        try:
            workflow.get_account(account_id)
            workflow.delete_manual_cash_booking(booking_id, int(request.form.get("expected_data_revision", "")))
        except ValueError:
            return render_account_detail(account_id, action_error="Rücknahme nicht möglich: Datenstand fehlt.", status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            return render_account_detail(account_id, action_error=f"Geldbuchung nicht zurückgenommen: {error.message}",
                                         status=409)
        return redirect(url_for("account_detail", account_id=account_id) + "#cash-bookings", code=303)

    def capital_action_context(account):
        """Kapitalmaßnahmen des Depots mit Rücknahme; nur über den Anwendungsadapter."""
        if account.kind != "position" or not hasattr(workflow, "list_capital_actions"):
            return {}
        instruments = {item.instrument_id: item.name for item in all_pages(workflow.list_instruments)}
        try:
            revision = workflow.get_overview(date.today(), (account.account_id,)).data_revision
            actions = workflow.list_capital_actions(account.account_id)
            suggestions = workflow.suggest_capital_actions(account.account_id)                 if hasattr(workflow, "suggest_capital_actions") else ()
            open_document_actions = (workflow.list_open_document_capital_actions(account.account_id)
                                     if hasattr(workflow, "list_open_document_capital_actions") else ())
        except ApplicationError:
            return {}
        suggestion_rows = [{
            "period": f"{item.previous_report_as_of.isoformat()} → {item.report_as_of.isoformat()}",
            "source": instruments.get(item.source_instrument_id, item.source_instrument_id),
            "destination": instruments.get(item.destination_instrument_id, item.destination_instrument_id),
            "quantity": item.quantity.text, "warnings": item.warnings,
            # Vorbelegung: Stichtag = neuer Report (Bewegungen am Stichtag zählen zum Report), Verhältnis 1:1.
            "url": url_for("new_capital_action", account_id=account.account_id, kind="merger",
                           source_instrument_id=item.source_instrument_id,
                           destination_instrument_id=item.destination_instrument_id, source_quantity=item.quantity.text,
                           destination_quantity=item.quantity.text, effective_date=item.report_as_of.isoformat(),
                           description=f"Wechsel laut Reports {item.previous_report_as_of.isoformat()} bis "
                                       f"{item.report_as_of.isoformat()}; Beleg fehlt"),
        } for item in suggestions]
        document_action_views = document_action_rows(open_document_actions)
        for row in document_action_views:
            row["url"] = url_for("open_document", document_id=row["document_id"]) if row["document_id"] else None
        return {"capital_actions": capital_action_rows(actions, instruments), "capital_action_revision": revision,
                "capital_action_suggestions": suggestion_rows,
                "open_document_capital_actions": document_action_views,
                "capital_action_saved": request.args.get("capital_action") if request.method == "GET" else None}

    def render_capital_action_form(account_id: str, *, action_error=None, values=None, status=200):
        """Fusion/Umtausch erfassen; Vorbelegung auch über Abfrageparameter (z. B. aus erkannten Reportwechseln)."""
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        if account.kind != "position":
            abort(404, description="Kapitalmaßnahmen nur für Depots")
        prefill = {key: request.args.get(key, "") for key in CAPITAL_ACTION_FIELDS if key != "event_id"} \
            if request.method == "GET" else {}
        form = {key: "" for key in CAPITAL_ACTION_FIELDS} | {"kind": "merger"} | {k: v for k, v in prefill.items() if v} \
            | dict(values or {})
        form["event_id"] = form.get("event_id") or "capital-" + secrets.token_hex(12)  # Wiederholungsschutz
        instruments = tuple(sorted(((item.instrument_id, f"{item.name} · {item.isin or item.wkn or 'ohne Kennung'}")
                                    for item in all_pages(workflow.list_instruments)), key=lambda value: value[1].casefold()))
        try:
            revision = workflow.get_overview(date.today(), (account_id,)).data_revision
        except ApplicationError as error:
            revision, action_error, status = "", action_error or f"Datenstand nicht lesbar: {error.message}", 409
        return render_template(
            "capital_action.html", account=account, action=form, kinds=tuple(CAPITAL_ACTION_KIND_LABELS.items()),
            instruments=instruments, action_error=action_error, revision=revision,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch, commit=commit, profile=profile), status

    def render_delivery_form(account_id: str, *, action_error=None, values=None, status=200):
        """V10-209: eigene Formularseite (Zieldepots nur hier, nicht auf der Depotseite)."""
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        if account.kind != "position":
            abort(404, description="Lieferungen nur für Depots")
        form = {key: "" for key in DELIVERY_FIELDS} | {"cost_currency": "EUR"} | dict(values or {})
        form["delivery_id"] = form.get("delivery_id") or secrets.token_hex(16)  # Wiederholungsschutz für dieses Formular
        targets = tuple(sorted(((item.account_id, item.name) for item in all_accounts()
                                if item.kind == "position" and item.account_id != account_id),
                               key=lambda value: value[1].casefold()))
        instruments = tuple(sorted(((item.instrument_id, f"{item.name} · {item.isin or item.wkn or 'ohne Kennung'}")
                                    for item in all_pages(workflow.list_instruments)), key=lambda value: value[1].casefold()))
        try:
            revision = workflow.get_overview(date.today(), (account_id,)).data_revision
        except ApplicationError as error:
            revision, action_error, status = "", action_error or f"Datenstand nicht lesbar: {error.message}", 409
        return render_template(
            "delivery.html", account=account, delivery=form, delivery_kinds=tuple(DELIVERY_KIND_LABELS.items()),
            delivery_targets=targets, instruments=instruments, action_error=action_error,
            delivery_revision=revision,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch, commit=commit, profile=profile), status

    def render_account_detail(account_id: str, *, action_error=None, opening_values=None, status=200):
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        cursor = request.args.get("cursor") or None if request.method == "GET" else None
        row = account_rows((account,))[0]
        if account.reference_account_id:
            try:
                row["reference"] = workflow.get_account(account.reference_account_id).name
            except ApplicationError:
                row["reference"] = "Konto nicht verfügbar"
        opened = None
        if request.method == "GET" and request.args.get("opened"):
            try:
                opened = workflow.get_opening(request.args["opened"])
            except ApplicationError:
                opened = None
        values = dict(opening_values or {})
        values.setdefault("opening_id", secrets.token_hex(16))  # Wiederholungsschutz für genau dieses Formular
        context = {"account": row, "bookings": None, "next_cursor": None, "notice": None, "error": None,
                   "is_continuation": cursor is not None, "branch": branch, "commit": commit, "profile": profile,
                   "action_error": action_error, "kind": account.kind, "account_currency": account.currency,
                   "card_settlement": bool(card_numbers(account)) and hasattr(workflow, "get_card_settlement"),
                   "opening": values, "opened": {
                       "date": opened.effective_date.isoformat(),
                       "value": f"{opened.amount.text} {opened.currency}" if opened.amount else f"{opened.quantity.text} Stück",
                       "cost": {"known": "Anschaffungskosten bekannt", "unknown": "Anschaffungskosten unbekannt"}.get(opened.cost_basis_status, ""),
                   } if opened else None,
                   "deactivated": request.method == "GET" and request.args.get("deactivated") == "1",
                   "closing_targets": closing_targets(account.account_id) if account.active else None,
                   "today": date.today().isoformat(),
                   "renamed": request.method == "GET" and request.args.get("renamed") == "1",
                   "linked": request.method == "GET" and request.args.get("linked") == "1",
                   "instruments": tuple(sorted(((item.instrument_id, f"{item.name} · {item.isin or item.wkn or 'ohne Kennung'}")
                                                for item in all_pages(workflow.list_instruments)), key=lambda value: value[1].casefold()))
                   if account.kind == "position" else (),
                   "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))}
        context["holdings"] = depot_holdings(account) if account.kind == "position" else None
        context.update(delivery_context(account))
        context.update(capital_action_context(account))
        context.update(cash_booking_context(account))
        if account.kind == "position" and hasattr(workflow, "get_depot_development"):
            as_of, _error, _navigation = as_of_navigation("account_detail", "#development", account_id=account_id)
            context["development"] = depot_development_view(account_id, as_of)
            context["timeline"] = depot_timeline(account_id, {item.account_id: item for item in all_accounts()})
            return render_template("account.html", **context), status
        # Buchungen ausschließlich über den Anwendungsvertrag search_transactions(Search); keine eigene SQL-Abfrage.
        search = getattr(workflow, "search_transactions", None)
        if search is None:
            context["notice"] = "Buchungsanzeige noch nicht verfügbar: Die Buchungssuche (V10-27) ist im Datenkern noch nicht umgesetzt."
            return render_template("account.html", **context), status
        try:
            page = search(Search(account_ids=(account_id,), include_inactive_accounts=True, cursor=cursor, limit=100))
        except ApplicationError as error:
            context["error"] = "Buchungen haben sich geändert; bitte von vorn laden." if error.code == ErrorCode.STALE_REVISION else error.message
            return render_template("account.html", **context), 409 if error.code == ErrorCode.STALE_REVISION else 400
        context["bookings"] = tuple({
            "date": item.booking_date.isoformat(),
            "kind": item.kind,
            "description": short_description(item.description, item.kind)[0],
            "amount": item.amount.text if item.amount else "Unbekannt",
            "currency": item.currency or "",
            "tone": amount_tone(item.amount.text if item.amount else None),
            "active": item.active,
        } for item in page.items)
        context["next_cursor"] = page.next_cursor
        return render_template("account.html", **context), status

    def instrument_label(instrument_id: str, cache: dict) -> tuple[str, str | None]:
        if instrument_id not in cache:
            try:
                # 30.11.2026: Stammdaten einmal je Anfrage für alle Wertpapiere statt einer Verbindung je Wertpapier.
                masters = _request_memo("instrument_masters", None,
                                        lambda: {item.instrument_id: item for item in all_pages(workflow.list_instruments)})
                found = masters.get(instrument_id) or _request_memo(
                    "instrument", instrument_id, lambda: workflow.get_instrument(instrument_id))
                isin = normalize_isin(found.isin)
                cache[instrument_id] = (found.name, url_for("instrument_logo", isin=isin) if isin else None)
            except ApplicationError:
                cache[instrument_id] = (f"Instrument {instrument_id[:8]}", None)
        return cache[instrument_id]

    def as_of_navigation(endpoint: str, anchor: str, **values):
        """Stichtag aus ?date= und Monatsschritte; nur Datumslogik."""
        today = date.today()
        as_of, error = parse_as_of(request.args.get("date") if request.method == "GET" else None, today)

        def link(value: date) -> str:
            return url_for(endpoint, date=value.isoformat(), **values) + anchor
        return as_of, error, {"as_of": as_of.isoformat(), "previous": link(shift(as_of, "month", -1)),
                              "next": link(shift(as_of, "month", 1)), "today": link(today)}

    def balance_history(as_of: date, *, account_ids=(), instrument_id=None, unit_of=None):
        """V10-69: Änderungstage bis zum Stichtag aus list_balance_history; kein Nachrechnen, unbekannt bleibt unbekannt."""
        result = {"rows": (), "next_url": None, "error": None, "available": hasattr(workflow, "list_balance_history")}
        if not result["available"]:
            return result
        cursor = request.args.get("history_cursor") or None
        try:
            page = workflow.list_balance_history(account_ids=account_ids, instrument_id=instrument_id, date_to=as_of,
                                                 cursor=cursor, limit=HISTORY_PAGE_SIZE)
        except ApplicationError as error:
            stale = error.code == ErrorCode.STALE_REVISION
            result["error"] = "Bestandsverlauf hat sich geändert; bitte von vorn laden." if stale and cursor else error.message
            return result
        def cause(point):
            """Nutzerauftrag 8. Dezember 2026: Ursache des Änderungstags aus dem Kern (Report, Vorgänge, Grundlage)."""
            parts = (["Report"] if getattr(point, "report", False) else []) + (
                ["Eröffnungsbestand"] if getattr(point, "opening", False) else []) + [
                KIND_LABELS.get(kind, kind) for kind in getattr(point, "event_kinds", ())]
            basis = getattr(point, "basis", None)
            text = " · ".join(parts) or "–"
            return {"cause": text, "cause_note": "berechnet" if basis == "calculated" else "ohne Report" if basis == "movements" else "",
                    "cause_title": {"report": "Bestand laut Depotreport am Stichtag (Vorgänge des Tages zählen zum Report)",
                                    "calculated": "Nach dem letzten Report mit Stückbewegungen fortgeschrieben",
                                    "movements": "Kein früherer Report: Bestand nur aus Stückbewegungen"}.get(basis, "")}

        result["rows"] = tuple({"date": point.as_of.isoformat(), "unit_of": unit_of(point) if unit_of else "",
                                **line_view(point, "Stück" if point.instrument_id else (point.currency or "")), **cause(point)}
                               for point in page.items)
        if page.next_cursor:
            args = {key: value for key, value in request.view_args.items()}
            result["next_url"] = url_for(request.endpoint, **args, date=as_of.isoformat(), history_cursor=page.next_cursor) + "#history"
        return result

    DEPOT_TOTAL_LABELS = {"market_value": "Kurswert", "purchase_value": "Kaufwert", "gain_loss": "Gewinn/Verlust",
                          "accrued_interest": "Stückzinsen"}

    def cached_depot_holdings(as_of: date, account_ids: tuple[str, ...], history: bool = False, closed: bool = True):
        """get_depot_holdings je Anfrage und Stichtag/Depotauswahl nur einmal abrufen (Seite nutzt Positionen und Summen).

        Den Reportverlauf (Abweichungsliste) nur laden, wenn die Seite ihn zeigt; er kostet den Großteil der Abfragezeit.
        closed=False: vollständig ausgebuchte Positionen lässt der Kern weg (Bestandsseite)."""
        if not closed:
            return _request_memo("depot_holdings_open", (as_of, tuple(account_ids)),
                                 lambda: workflow.get_depot_holdings(as_of, tuple(account_ids), include_history=False,
                                                                     include_closed=False, include_combined=True))
        if history:
            return _request_memo("depot_holdings_history", (as_of, tuple(account_ids)),
                                 lambda: workflow.get_depot_holdings(as_of, tuple(account_ids)))
        return _request_memo("depot_holdings", (as_of, tuple(account_ids)),
                             lambda: workflow.get_depot_holdings(as_of, tuple(account_ids), include_history=False))

    def depot_totals_view(as_of: date, account_id: str) -> tuple:
        """V10-88: Summen je Kennzahl und Währung eines Depots aus DepotHoldings.totals; keine Rechnung in der GUI."""
        if getattr(workflow, "get_depot_holdings", None) is None:
            return ()
        try:
            holdings = cached_depot_holdings(as_of, (account_id,))
        except ApplicationError:
            return ()
        # Nutzerauftrag 21.12.2026: fehlende Reportwerte durch berechnete Werte des Kerns ersetzt (wie /neu/bestand,
        # DepotHoldings.totals_with_calculated); die Zahl berechneter Werte wird je Summe ausgewiesen.
        with_calculated = getattr(holdings, "totals_with_calculated", None)
        totals = with_calculated if with_calculated is not None else getattr(holdings, "totals", ())
        calculated = {(metric, currency): count for metric, currency, count in (getattr(holdings, "calculated_counts", None) or ())}
        by_instrument = {item.instrument_id: item for item in getattr(holdings, "items", ())}
        names = instrument_names() if any(getattr(total, "unavailable_instrument_ids", ()) for total in totals) else {}
        rows = []
        for total in totals:
            # Nicht ausgewiesene Stückzinsen (Aktien, ETFs) sind keine Lücke: Zeile entfällt (29.11.2026).
            if total.metric == "accrued_interest" and total.completeness == "not_reported":
                continue
            # Vollständig belegte Stückzinsen von genau 0 ausblenden (Nutzerentscheidung 2. Dezember 2026);
            # bei Lücken bleibt die Zeile, damit die fehlenden Positionen sichtbar sind.
            if (total.metric == "accrued_interest" and total.amount is not None and not total.unavailable_count
                    and Decimal(total.amount.text) == 0):
                continue
            gaps = []
            for instrument_id in getattr(total, "unavailable_instrument_ids", ()):
                holding = by_instrument.get(instrument_id)
                status = getattr(holding, "status", None)
                gaps.append({
                    "name": names.get(instrument_id, (instrument_id, None))[0],
                    "url": url_for("instrument_detail", instrument_id=instrument_id, date=as_of.isoformat()) + "#holdings",
                    "reason": ("kein Report, nur Buchungen" if status == "bookings_only"
                               else "Wert ohne Währung im Report" if total.completeness == "unknown"
                               else f"im Report {('vom ' + holding.report_as_of.isoformat()) if getattr(holding, 'report_as_of', None) else ''} nicht ausgewiesen".replace("  ", " ")),
                })
            rows.append({
                "metric": DEPOT_TOTAL_LABELS.get(total.metric, total.metric), "metric_code": total.metric,
                "currency": total.currency or ("–" if total.completeness == "not_reported" else "Währung unbekannt"),
                "completeness": total.completeness,
                "amount": (_cent_money_view if calculated.get((total.metric, total.currency)) else _money_view)(
                    total.amount, total.currency, signed=True),
                "calculated": calculated.get((total.metric, total.currency), 0),
                "holding_count": total.holding_count, "unavailable_count": total.unavailable_count, "gaps": tuple(gaps),
            })
        return tuple(rows)

    def depot_report_data(as_of: date, account_ids=(), instrument_id=None, history: bool = True, closed: bool = True):
        """Reportbestände und Abstimmungen ausschließlich aus dem Anwendungskern; history=False ohne Abweichungsliste,
        closed=False ohne vollständig ausgebuchte Positionen (Regel im Kern)."""
        result = {"rows": (), "deviations": (), "error": None, "available": hasattr(workflow, "get_depot_holdings")}
        if getattr(workflow, "get_depot_holdings", None) is None:
            return result
        try:
            holdings = cached_depot_holdings(as_of, tuple(account_ids), history, closed)
        except ApplicationError as error:
            result["error"] = error.message
            return result
        accounts = {account.account_id: account for account in all_accounts()}
        instruments = {}
        masters = {}
        # Stammdaten aller angezeigten Wertpapiere mit einem Aufruf statt einer Verbindung je Wertpapier (29.11.2026).
        wanted = tuple(dict.fromkeys(item.instrument_id for item in (*holdings.items, *getattr(holdings, "report_history", ()))
                                     if instrument_id is None or item.instrument_id == instrument_id))
        if wanted and getattr(workflow, "get_instruments", None) is not None:
            for master in workflow.get_instruments(wanted):
                masters[master.instrument_id] = master
                instruments[master.instrument_id] = master.name
        def labels(account_id, target_instrument_id):
            account = accounts.get(account_id)
            if target_instrument_id not in instruments:
                try:
                    masters[target_instrument_id] = workflow.get_instrument(target_instrument_id)
                    instruments[target_instrument_id] = masters[target_instrument_id].name
                except ApplicationError:
                    instruments[target_instrument_id] = f"Instrument {target_instrument_id[:8]}"
            return (account.name if account else f"Depot {account_id[:8]}", instruments[target_instrument_id])
        visible = []
        for item in holdings.items:
            if instrument_id is not None and item.instrument_id != instrument_id:
                continue
            account_name, instrument_name = labels(item.account_id, item.instrument_id)
            visible.append({
                "account": account_name,
                "instrument": instrument_name,
                "account_id": item.account_id,
                "instrument_id": item.instrument_id,
                "report_as_of": item.report_as_of.isoformat() if item.report_as_of else "Kein Report",
                "reported": _quantity_text(item.report_quantity),
                "current": _quantity_text(item.current_quantity),
                "status": DEPOT_HOLDING_STATUS_LABELS.get(item.status, item.status),
                "status_code": item.status,
                "difference": _quantity_text(item.report_difference),
                "document_url": url_for("open_document", document_id=item.source_document_id) if item.source_document_id else None,
                "transactions_url": url_for("transactions_page", account=item.account_id, instrument=item.instrument_id),
                **_instrument_identity(masters.get(item.instrument_id)),
                "market_value": _money_view(getattr(item, "market_value", None), getattr(item, "market_value_currency", None)),
                "purchase_value": _money_view(getattr(item, "purchase_value", None), getattr(item, "purchase_value_currency", None)),
                "gain_loss": _money_view(getattr(item, "gain_loss", None), getattr(item, "gain_loss_currency", None), signed=True),
                "accrued_interest": _money_view(getattr(item, "accrued_interest", None), getattr(item, "accrued_interest_currency", None)),
                "price": _money_view(getattr(item, "price", None), getattr(item, "price_currency", None)),
                "return_ratio": getattr(item, "report_return_ratio", None),
                "custody_type": getattr(item, "custody_type", None),
                "entry_price": _rational_money_view(getattr(item, "entry_price", None), getattr(item, "entry_price_currency", None)),
                "entry_price_source": getattr(item, "entry_price_source", None),
                # Nutzerentscheidung 28. November 2026: Einstand aus dem CSV-Export desselben Stichtags.
                # Nutzerentscheidung 1. Dezember 2026: Report ohne Einstand, Einstand aus dem letzten CSV-Export davor.
                "entry_basis": (f"laut CSV-Export vom {item.entry_basis_date:%d.%m.%Y}, {_quantity_text(item.entry_basis_quantity)} Stück"
                                if getattr(item, "entry_basis_date", None) is not None and item.entry_basis_quantity is not None
                                else f"Stand CSV-Export, {_quantity_text(item.entry_basis_quantity)} Stück"
                                if getattr(item, "entry_basis_quantity", None) is not None else None),
                "entry_document_url": (url_for("open_document", document_id=item.entry_document_id)
                                       if getattr(item, "entry_document_id", None) else None),
                "wkn": getattr(item, "security_wkn", None) or _instrument_identity(masters.get(item.instrument_id)).get("wkn"),
                "price_date": item.price_date.isoformat() if getattr(item, "price_date", None) else None,
                "fifo_cost": _rational_money_view(getattr(item, "fifo_cost_basis", None), getattr(item, "fifo_cost_currency", None)),
                # Nutzerauftrag 8. Dezember 2026: Wertentwicklung aus Buchungen zum Reportstichtag (Werte aus dem Kern).
                "calculated_purchase_value": _rounded_rational_view(getattr(item, "calculated_purchase_value", None),
                                                                    getattr(item, "calculated_value_currency", None)),
                "calculated_gain_loss": _rounded_rational_view(getattr(item, "calculated_gain_loss", None),
                                                               getattr(item, "calculated_value_currency", None), signed=True),
                "calculated_return_ratio": getattr(item, "calculated_return_ratio", None),
                # Nutzerauftrag 8. Dezember 2026: ohne Report letzter Abrechnungskurs und Kurswert daraus (Kern).
                "calculated_market_value": _rounded_rational_view(getattr(item, "calculated_market_value", None),
                                                                  getattr(item, "last_trade_price_currency", None)),
                "last_trade_price": _rational_money_view(getattr(item, "last_trade_price", None),
                                                         getattr(item, "last_trade_price_currency", None)),
                "last_trade_price_date": (item.last_trade_price_date.isoformat()
                                          if getattr(item, "last_trade_price_date", None) else None),
                # Nutzerauftrag 1. Dezember 2026: Abgleich Bank-Einstand gegen Belege (Werte aus dem Kern).
                "document_entry_price": _rounded_rational_view(getattr(item, "document_entry_price", None),
                                                               getattr(item, "document_entry_price_currency", None)),
                "entry_price_difference": _rounded_rational_view(getattr(item, "entry_price_difference", None),
                                                                 getattr(item, "entry_price_currency", None), signed=True),
                **_api_price_view(item),
                "valuation": _valuation_view(item),
            })
        deviations = []
        for item in getattr(holdings, "report_history", ()):
            if instrument_id is not None and item.instrument_id != instrument_id:
                continue
            if item.difference is None or item.difference.numerator == 0:
                continue
            account_name, instrument_name = labels(item.account_id, item.instrument_id)
            deviations.append({
                "account": account_name,
                "instrument": instrument_name,
                "report_as_of": item.report_as_of.isoformat(),
                "reported": _quantity_text(item.reported_quantity),
                "expected": _quantity_text(item.expected_quantity),
                "difference": _quantity_text(item.difference),
                "document_url": url_for("open_document", document_id=item.source_document_id) if item.source_document_id else None,
                # Nachvollziehbarkeit: Vorreport + Stückbuchungen danach = „Laut Buchungen“ (Werte aus dem Kern).
                "previous_as_of": item.previous_report_as_of.isoformat() if getattr(item, "previous_report_as_of", None) else None,
                "previous": _quantity_text(getattr(item, "previous_reported_quantity", None)),
                "booked": _quantity_text(getattr(item, "booked_quantity", None)),
                "booking_count": getattr(item, "booking_count", 0),
                "bookings": tuple({
                    "date": booking.effective_date.isoformat(), "kind": KIND_LABELS.get(booking.kind, booking.kind),
                    "quantity": _quantity_text(booking.quantity),
                    "url": url_for("transaction_detail", event_id=booking.event_id),
                } for booking in getattr(item, "bookings", ())),
                "transactions_url": url_for(
                    "transactions_page", account=item.account_id, instrument=item.instrument_id,
                    to=item.report_as_of.isoformat(),
                    **({"from": (item.previous_report_as_of + timedelta(days=1)).isoformat()}
                       if getattr(item, "previous_report_as_of", None) else {})),
            })
        result["rows"] = tuple(sorted(visible, key=lambda row: (row["account"].casefold(), row["instrument"].casefold())))
        # Nutzerauftrag 21.12.2026: Kurswert auch auf der Kontoseite; Summe je Währung aus dem Kern
        # (DepotHoldings.totals_with_calculated, dieselbe Summe wie in /neu/bestand).
        if instrument_id is None:
            result["market_totals"] = tuple(
                {"amount": _cent_money_view(total.amount, total.currency), "completeness": total.completeness,
                 "holding_count": total.holding_count, "unavailable_count": total.unavailable_count}
                for total in (getattr(holdings, "totals_with_calculated", None) or ())
                if total.metric == "market_value" and total.currency)
        result["deviations"] = tuple(sorted(deviations, key=lambda row: (row["report_as_of"], row["account"].casefold(), row["instrument"].casefold()), reverse=True))
        return result

    def depot_holdings(account):
        """Depotbestand und Referenzkonto zum Stichtag ausschließlich über get_overview(as_of, account_ids)."""
        as_of, date_error, navigation = as_of_navigation("account_detail", "#holdings", account_id=account.account_id)
        result = {**navigation, "error": date_error, "positions": (), "hidden_zero": 0, "reference": None}
        reference_id = account.reference_account_id
        try:
            # V10-103: exakte Nullbestände blendet der Kern aus und zählt sie (hidden_zero_count).
            overview = workflow.get_overview(as_of, (account.account_id,), include_zero=False)
            reference_overview = workflow.get_overview(as_of, (reference_id,)) if reference_id else None
        except ApplicationError as error:
            result["error"] = error.message
            return result
        result["hidden_zero"] = overview.hidden_zero_count
        cache, positions = {}, []
        for line in overview.lines:
            if line.account_id != account.account_id:
                continue
            if line.instrument_id is None:
                positions.append({**line_view(line, line.currency or ""), "name": line.currency or "Geld", "logo_url": None,
                                  "instrument_url": None, "transactions_url": url_for("transactions_page", account=account.account_id)})
                continue
            name, logo = instrument_label(line.instrument_id, cache)
            positions.append({**line_view(line, "Stück"), "name": name, "logo_url": logo,
                              "instrument_url": url_for("instrument_detail", instrument_id=line.instrument_id, date=as_of.isoformat()),
                              "transactions_url": url_for("transactions_page", account=account.account_id, instrument=line.instrument_id)})
        result["positions"] = tuple(sorted(positions, key=lambda value: value["name"].casefold()))
        result["report_data"] = depot_report_data(as_of, (account.account_id,))
        result["history"] = balance_history(
            as_of, account_ids=(account.account_id,),
            unit_of=lambda point: instrument_label(point.instrument_id, cache)[0] if point.instrument_id else (point.currency or ""))
        if reference_id:
            try:
                reference = workflow.get_account(reference_id)
                reference_name = reference.name
            except ApplicationError:
                reference_name = "Konto nicht verfügbar"
            result["reference"] = {
                "name": reference_name, "url": url_for("account_detail", account_id=reference_id, date=as_of.isoformat()),
                # Ohne Betrag und mit Status „unbekannt“ fehlt laut Schnittstelle.md der belegte Ausgangsstand (Eröffnung).
                "lines": tuple({**line_view(line, line.currency or ""), "no_start": line.value is None and line.completeness == "unknown"}
                               for line in reference_overview.lines if line.account_id == reference_id and line.instrument_id is None),
                "opening_url": url_for("account_detail", account_id=reference_id) + "#opening-form",
            }
        result["cash_links"] = depot_cash_links(account, as_of)
        return result

    def depot_cash_links(account, as_of):
        """V10-93: verknüpfte Geldkonten des Depots mit Rolle, Gültigkeit, Standard und Saldo zum Stichtag (nur Kernwerte)."""
        try:
            links = workflow.list_depot_cash_account_links(account.account_id)
        except ApplicationError as error:
            return {"error": error.message, "rows": (), "options": ()}
        accounts = {item.account_id: item for item in all_accounts()}
        balances = {}
        linked_ids = tuple(dict.fromkeys(link.cash_account_id for link in links))
        if linked_ids:
            try:
                for line in workflow.get_overview(as_of, linked_ids).lines:
                    if line.instrument_id is None:
                        balances.setdefault(line.account_id, []).append(
                            {**line_view(line, line.currency or ""), "no_start": line.value is None and line.completeness == "unknown"})
            except ApplicationError:
                balances = {}
        rows = []
        for link in sorted(links, key=lambda value: (value.valid_to is not None, value.role, value.valid_from or "")):
            cash = accounts.get(link.cash_account_id)
            rows.append({
                "link_id": link.link_id, "revision": link.revision, "role": DEPOT_LINK_ROLES.get(link.role, link.role),
                "role_code": link.role, "valid_from": link.valid_from or "unbegrenzt", "valid_to": link.valid_to or "offen",
                "open": link.valid_to is None, "default": link.is_default, "cash_account_id": link.cash_account_id,
                "raw_from": link.valid_from, "raw_to": link.valid_to,
                "name": cash.name if cash else "Konto nicht verfügbar",
                "url": url_for("account_detail", account_id=link.cash_account_id, date=as_of.isoformat()),
                "opening_url": url_for("account_detail", account_id=link.cash_account_id) + "#opening-form",
                "balances": tuple(balances.get(link.cash_account_id, ())),
            })
        options = tuple((item.account_id, item.name + ("" if item.active else " · deaktiviert"))
                        for item in sorted(accounts.values(), key=lambda value: value.name.casefold()) if item.kind == "cash")
        return {"error": None, "rows": tuple(rows), "options": options, "roles": tuple(DEPOT_LINK_ROLES.items())}

    def depot_link_error(account_id: str, message: str, error: ApplicationError | None = None):
        status = 400
        if error is not None:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            status = 409 if error.code == ErrorCode.STALE_REVISION else 400
            message = f"{message}: " + ("Verknüpfung wurde inzwischen geändert; bitte neu laden." if status == 409 else error.message)
        return render_account_detail(account_id, action_error=message, status=status)

    @app.post("/accounts/<account_id>/cash-links")
    def save_depot_cash_link(account_id: str):
        """Geldkonto mit dem Depot verknüpfen oder bestehende Verknüpfung zum Standard machen (Revision, Formularschutz)."""
        form = request.form
        link_id = form.get("link_id") or None
        try:
            expected = int(form["expected_revision"]) if link_id else None
            value = DepotCashAccountLinkInput(account_id, form.get("cash_account_id", ""), form.get("role", "settlement"),
                                              form.get("valid_from") or None, form.get("valid_to") or None,
                                              form.get("is_default") == "1", link_id)
        except (KeyError, ValueError) as error:
            return depot_link_error(account_id, f"Nicht gespeichert: {error}" if str(error) else "Nicht gespeichert: Eingabe unvollständig")
        previous = ()
        try:
            if value.is_default:
                # Standardwechsel: bisherigen offenen Standard derselben Rolle zuerst zurücknehmen; Überschneidungen prüft der Kern.
                previous = tuple(link for link in workflow.list_depot_cash_account_links(account_id)
                                 if link.is_default and link.role == value.role and link.valid_to is None and link.link_id != link_id)
                for link in previous:
                    workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
                        link.depot_account_id, link.cash_account_id, link.role, link.valid_from, link.valid_to, False, link.link_id), link.revision)
            workflow.save_depot_cash_account_link(value, expected)
        except ApplicationError as error:
            for link in previous:  # Standard wiederherstellen, falls die neue Verknüpfung abgelehnt wurde
                try:
                    current = next(item for item in workflow.list_depot_cash_account_links(account_id) if item.link_id == link.link_id)
                    if not current.is_default:
                        workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
                            link.depot_account_id, link.cash_account_id, link.role, link.valid_from, link.valid_to, True, link.link_id),
                            current.revision)
                except (ApplicationError, StopIteration):
                    pass
            return depot_link_error(account_id, "Nicht gespeichert", error)
        return redirect(url_for("account_detail", account_id=account_id, linked="1") + "#cash-links", code=303)

    @app.post("/accounts/<account_id>/cash-links/<link_id>/close")
    def close_depot_cash_link(account_id: str, link_id: str):
        """Gültigkeit einer Verknüpfung beenden; die Verknüpfung bleibt als Historie erhalten."""
        try:
            expected = int(request.form.get("expected_revision", ""))
        except ValueError:
            return depot_link_error(account_id, "Nicht beendet: Erwartete Revision fehlt oder ist ungültig.")
        try:
            workflow.close_depot_cash_account_link(link_id, request.form.get("valid_to", ""), expected)
        except ApplicationError as error:
            return depot_link_error(account_id, "Nicht beendet", error)
        return redirect(url_for("account_detail", account_id=account_id, linked="1") + "#cash-links", code=303)

    @app.post("/accounts/<account_id>/rename")
    def rename_account(account_id: str):
        """V10-106: Umbenennen über die Anwendungsmethode, revisionsgeschützt."""
        try:
            workflow.rename_account(account_id, request.form.get("name", ""), int(request.form.get("expected_revision", "")))
        except ValueError:
            return render_account_detail(account_id, action_error="Erwartete Konto-Revision fehlt oder ist ungültig.", status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            stale = error.code == ErrorCode.STALE_REVISION
            message = "Konto wurde inzwischen geändert; bitte erneut prüfen." if stale else error.message
            return render_account_detail(account_id, action_error=f"Nicht umbenannt: {message}", status=409 if stale else 400)
        return redirect(url_for("account_detail", account_id=account_id, renamed="1"), code=303)

    @app.post("/accounts/<account_id>/delete")
    def delete_account(account_id: str):
        """V10-106: hartes Löschen nur für unbenutzte Konten; die Prüfung liegt im Kern."""
        if request.form.get("confirm") != "1":
            return render_account_detail(account_id, action_error="Zum Löschen bitte die Bestätigung anhaken.", status=400)
        try:
            account = workflow.get_account(account_id)
            workflow.delete_account(account_id, int(request.form.get("expected_revision", "")))
        except ValueError:
            return render_account_detail(account_id, action_error="Erwartete Konto-Revision fehlt oder ist ungültig.", status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            stale = error.code == ErrorCode.STALE_REVISION
            message = "Konto wurde inzwischen geändert; bitte erneut prüfen." if stale else error.message
            return render_account_detail(account_id, action_error=f"Nicht gelöscht: {message}", status=409 if stale else 400)
        return redirect(url_for("accounts_page", deleted=account.name), code=303)

    @app.post("/accounts/<account_id>/deactivate")
    def deactivate_account(account_id: str):
        if request.form.get("confirm") != "1":
            return render_account_detail(account_id, action_error="Zum Deaktivieren bitte die Bestätigung anhaken.", status=400)
        try:
            closing_date = date.fromisoformat(request.form["closing_date"]) if request.form.get("closing_date") else None
        except ValueError:
            return render_account_detail(account_id, action_error="Abschlusstag ist kein gültiges Datum.", status=400)
        previewed_date = request.form.get("previewed_closing_date")
        submitted_date = (closing_date or date.today()).isoformat()
        if previewed_date is not None and previewed_date != submitted_date:
            try:
                account = workflow.get_account(account_id)
                return render_accounts(
                    edit_form=form_from_account(account), deactivation_prompt=True, closing_date=submitted_date,
                    target_account_id=request.form.get("target_account_id") or None,
                    prompt_notice="Der Abschlusstag wurde geändert. Saldo und Zielauswahl wurden für dieses Datum aktualisiert; bitte vor der Bestätigung erneut prüfen.",
                )
            except ApplicationError as error:
                if error.code == ErrorCode.NOT_FOUND:
                    abort(404, description=error.message)
                return render_account_detail(account_id, action_error=error.message, status=409)
        try:
            workflow.deactivate_account(account_id, int(request.form.get("expected_revision", "")), closing_date,
                                        request.form.get("target_account_id") or None)
        except ValueError:
            return render_account_detail(account_id, action_error="Erwartete Konto-Revision fehlt oder ist ungültig.", status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            message = "Konto wurde inzwischen geändert; bitte erneut prüfen." if error.code == ErrorCode.STALE_REVISION else error.message
            return render_account_detail(account_id, action_error=f"Nicht deaktiviert: {message}", status=409 if error.code == ErrorCode.STALE_REVISION else 400)
        return redirect(url_for("account_detail", account_id=account_id, deactivated="1"), code=303)

    @app.post("/accounts/<account_id>/openings")
    def record_opening(account_id: str):
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        entered = {key: request.form.get(key, "") for key in ("opening_id", "effective_date", "amount", "instrument_id", "quantity",
                                                               "acquired_on", "acquisition_cost", "cost_currency", "note")}
        opening_id = entered["opening_id"].strip()
        if opening_id:
            # Erneutes Absenden desselben Formulars legt keinen zweiten Startbestand an.
            try:
                existing = workflow.get_opening(opening_id)
            except ApplicationError:
                existing = None
            if existing is not None:
                if existing.account_id != account_id:
                    return render_account_detail(account_id, action_error="Formularkennung gehört zu einem anderen Konto; bitte Seite neu laden.", status=409)
                return redirect(url_for("account_detail", account_id=account_id, opened=opening_id), code=303)
        try:
            saved = workflow.record_opening(opening_input_from_form(request.form, account))
        except OpeningFormError as error:
            return render_account_detail(account_id, action_error=f"Eröffnung nicht gespeichert: {error}", opening_values=entered, status=400)
        except ApplicationError as error:
            return render_account_detail(account_id, action_error=f"Eröffnung nicht gespeichert: {error.message}", opening_values=entered,
                                         status=404 if error.code == ErrorCode.NOT_FOUND else 400)
        return redirect(url_for("account_detail", account_id=account_id, opened=saved.opening_id), code=303)

    @app.get("/accounts/<account_id>/deliveries/new")
    def new_delivery(account_id: str):
        prefill = {key: request.args.get(key, "") for key in DELIVERY_FIELDS if key != "delivery_id" and request.args.get(key)}
        return render_delivery_form(account_id, values=prefill)

    @app.get("/realized-gains")
    def realized_gains_page():
        """Realisierte Gewinne je Verkauf; Werte ausschließlich aus get_realized_gains."""
        accounts = sorted((item for item in all_accounts() if item.kind == "position"),
                          key=lambda item: (not item.active, item.name.casefold()))
        selected = tuple(value for value in request.args.getlist("account") if value)
        error, year = None, None
        if request.args.get("year"):
            try:
                year = int(request.args["year"])
            except ValueError:
                error = "Jahr bitte als Zahl angeben."
        context = {"year": year, "selected": set(selected), "error": error, "view": None, "years": (),
                   "account_options": tuple({"id": item.account_id,
                                             "name": item.name + ("" if item.active else " (deaktiviert)")}
                                            for item in accounts)}
        if error is None:
            try:
                report = workflow.get_realized_gains(year, selected)
            except ApplicationError as failure:
                context["error"] = failure.message
            else:
                names = {item.account_id: item.name for item in all_accounts()}
                instruments = {key: value[0] for key, value in instrument_names().items()}
                context["years"] = tuple(
                    {"label": str(value), "active": value == year,
                     "url": url_for("realized_gains_page", year=value, account=list(selected))} for value in report.years)
                context["all_years_url"] = url_for("realized_gains_page", account=list(selected))
                context["view"] = realized_view(
                    report, names, instruments,
                    lambda account_id: url_for("account_detail", account_id=account_id),
                    lambda instrument_id: url_for("instrument_detail", instrument_id=instrument_id),
                    lambda event_id: url_for("transaction_detail", event_id=event_id),
                    lambda item: url_for("new_delivery", account_id=item.account_id, kind="inbound",
                                         instrument_id=item.instrument_id, quantity=item.uncovered_quantity.display(6)
                                         .rstrip("0").rstrip("."),
                                         note=f"Kaufposten für Verkauf vom {item.sale_date.isoformat()} nachgereicht"))
        return render_template("realized_gains.html", **context, branch=branch, commit=commit, profile=profile)

    @app.post("/accounts/<account_id>/deliveries")
    def record_delivery(account_id: str):
        """V10-209: Ein-/Auslieferung oder Übertrag; erneutes Absenden derselben Formularkennung bucht nicht doppelt."""
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        entered = {key: request.form.get(key, "") for key in DELIVERY_FIELDS}
        delivery_id = entered["delivery_id"].strip()
        if delivery_id and any(item.delivery_id == delivery_id for item in workflow.list_security_deliveries(account.account_id)):
            return redirect(url_for("account_detail", account_id=account_id, delivered=delivery_id) + "#deliveries", code=303)
        try:
            expected = int(request.form.get("expected_data_revision", ""))
            saved = workflow.record_security_delivery(delivery_input_from_form(request.form, account_id, expected))
        except (ValueError, OpeningFormError) as error:
            return render_delivery_form(account_id, action_error=f"Lieferung nicht gespeichert: {error}",
                                        values=entered, status=400)
        except ApplicationError as error:
            message =("Daten wurden inzwischen geändert; bitte Eingaben prüfen und erneut speichern."
                       if error.code == ErrorCode.STALE_REVISION else error.message)
            return render_delivery_form(account_id, action_error=f"Lieferung nicht gespeichert: {message}",
                                        values=entered, status=409 if error.code == ErrorCode.STALE_REVISION else 400)
        return redirect(url_for("account_detail", account_id=account_id, delivered=saved.delivery_id) + "#deliveries", code=303)

    @app.get("/accounts/<account_id>/capital-actions/new")
    def new_capital_action(account_id: str):
        return render_capital_action_form(account_id)

    @app.post("/accounts/<account_id>/capital-actions")
    def record_capital_action(account_id: str):
        """Fusion/Umtausch buchen; erneutes Absenden desselben Formulars bucht nicht doppelt (Vorgangs-ID)."""
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        entered = {key: request.form.get(key, "") for key in CAPITAL_ACTION_FIELDS}
        event_id = entered["event_id"].strip()
        if event_id and any(item.event_id == event_id for item in workflow.list_capital_actions(account.account_id)):
            return redirect(url_for("account_detail", account_id=account_id, capital_action=event_id) + "#capital-actions", code=303)
        try:
            expected = int(request.form.get("expected_data_revision", ""))
            report = workflow.apply_capital_action(capital_action_input_from_form(request.form, account_id, expected))
        except (ValueError, OpeningFormError) as error:
            return render_capital_action_form(account_id, action_error=f"Nicht gebucht: {error}", values=entered, status=400)
        except ApplicationError as error:
            message = ("Daten wurden inzwischen geändert; bitte Eingaben prüfen und erneut buchen."
                       if error.code == ErrorCode.STALE_REVISION else error.message)
            return render_capital_action_form(account_id, action_error=f"Nicht gebucht: {message}", values=entered,
                                              status=409 if error.code == ErrorCode.STALE_REVISION else 400)
        return redirect(url_for("account_detail", account_id=account_id, capital_action=report.event_id)
                        + "#capital-actions", code=303)

    @app.post("/accounts/<account_id>/capital-actions/<event_id>/revert")
    def revert_capital_action_route(account_id: str, event_id: str):
        try:
            workflow.get_account(account_id)
            workflow.revert_capital_action(event_id, int(request.form.get("expected_data_revision", "")))
        except ValueError:
            return render_account_detail(account_id, action_error="Rücknahme nicht möglich: Datenstand fehlt.", status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            return render_account_detail(account_id, action_error=f"Kapitalmaßnahme nicht zurückgenommen: {error.message}",
                                         status=409)
        return redirect(url_for("account_detail", account_id=account_id) + "#capital-actions", code=303)

    @app.post("/accounts/<account_id>/transfer-legs/pair")
    def pair_transfer_legs_route(account_id: str):
        """Parserauftrag 4.42: offene Übertragsbelege erneut paaren (z. B. nachdem Depot oder Wertpapier angelegt wurde)."""
        try:
            workflow.get_account(account_id)
            workflow.pair_transfer_legs()
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            return render_account_detail(account_id, action_error=f"Paarung nicht möglich: {error.message}", status=409)
        return redirect(url_for("account_detail", account_id=account_id) + "#deliveries", code=303)

    @app.post("/accounts/<account_id>/deliveries/<delivery_id>/delete")
    def delete_delivery(account_id: str, delivery_id: str):
        try:
            workflow.get_account(account_id)
            workflow.delete_security_delivery(delivery_id, int(request.form.get("expected_data_revision", "")))
        except ValueError:
            return render_account_detail(account_id, action_error="Rücknahme nicht möglich: Datenstand fehlt.", status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            return render_account_detail(account_id, action_error=f"Lieferung nicht zurückgenommen: {error.message}",
                                         status=409)
        return redirect(url_for("account_detail", account_id=account_id) + "#deliveries", code=303)

    @app.get("/accounts/<account_id>/edit")
    def edit_account(account_id: str):
        try:
            account = workflow.get_account(account_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        try:
            return render_accounts(
                edit_form=form_from_account(account),
                deactivation_prompt=request.args.get("deactivate") == "1",
                closing_date=request.args.get("closing_date"),
                target_account_id=request.args.get("target_account_id"),
            )
        except AccountFormError as error:
            return render_accounts(error=str(error), status=400)

    @app.post("/accounts/<account_id>/settings")
    def account_setting(account_id: str):
        try:
            account = workflow.get_account(account_id)
            expected_revision = int(request.form.get("expected_revision", ""))
            setting = request.form.get("setting")
            if setting == "active":
                values = request.form.getlist("active")
                if not values or values[-1] not in {"0", "1"}:
                    raise ValueError("Aktivstatus fehlt oder ist ungültig.")
                active = values[-1] == "1"
                if active:
                    updated = workflow.activate_account(account_id, expected_revision)
                    return redirect(url_for("accounts_page", saved=updated.account_id, _anchor=f"konto-{account_id}", **accounts_view_args()), code=303)
                if account.active:
                    return redirect(url_for("edit_account", account_id=account_id, deactivate="1") + "#deactivate-form", code=303)
                return redirect(url_for("accounts_page"), code=303)
            if setting == "include_in_total":
                values = request.form.getlist("include_in_total")
                if not values or values[-1] not in {"0", "1"}:
                    raise ValueError("Einbezug in den Gesamtsaldo fehlt oder ist ungültig.")
                updated = workflow.set_account_total_inclusion(account_id, expected_revision, values[-1] == "1")
                return redirect(url_for("accounts_page", saved=updated.account_id, _anchor=f"konto-{account_id}", **accounts_view_args()), code=303)
            if setting == "dashboard_cash":
                values = request.form.getlist("dashboard_cash")
                if not values or values[-1] not in {"0", "1"}:
                    raise ValueError("Auswahl für das Dashboard fehlt oder ist ungültig.")
                workflow.set_dashboard_cash_account(account_id, values[-1] == "1")
                return redirect(url_for("accounts_page", saved=account_id, _anchor=f"konto-{account_id}", **accounts_view_args()), code=303)
            if setting == "cash_terms":
                workflow.save_cash_terms({account_id: cash_terms_from_form(account_id)})
                return redirect(url_for("accounts_page", saved=account_id, _anchor=f"konto-{account_id}", **accounts_view_args()), code=303)
            raise ValueError("Unbekannte Kontoeinstellung.")
        except ValueError as error:
            return render_accounts(error=str(error), open_id=account_id, status=400)
        except ApplicationError as error:
            if error.code == ErrorCode.NOT_FOUND:
                abort(404, description=error.message)
            message = "Konto wurde inzwischen geändert; bitte erneut prüfen." if error.code == ErrorCode.STALE_REVISION else error.message
            return render_accounts(error=message, open_id=account_id, status=409 if error.code == ErrorCode.STALE_REVISION else 400)

    @app.post("/accounts")
    def save_account():
        account_id = request.form.get("account_id", "").strip()
        current = None
        if account_id:
            try:
                current = workflow.get_account(account_id)
            except ApplicationError as error:
                abort(404, description=error.message)
        form = request.form
        if not form.get("institution", "").strip() and form.get("iban", "").strip() and form.get("account_type") != "credit_card":
            # V10-41: leere Bank aus der IBAN vorausfüllen (auch ohne JavaScript); eigene Eingabe hat Vorrang.
            suggested = bank_suggestion(form.get("iban"))["bank"]
            if suggested:
                form = form.copy()
                form["institution"] = suggested
        try:
            value, expected_revision = account_input_from_form(form, current)
            saved = workflow.save_account(value, expected_revision)
        except (AccountFormError, ApplicationError) as error:
            message = error.message if isinstance(error, ApplicationError) else str(error)
            status = 409 if isinstance(error, ApplicationError) and error.code == ErrorCode.STALE_REVISION else 400
            entered = form_from_request(form, current)
            if current is not None:
                return render_accounts(edit_form=entered, error=message, status=status)
            if entered.is_cash:
                return render_accounts(cash_form=entered, error=message, status=status)
            return render_accounts(depot_form=entered, error=message, status=status)
        return redirect(url_for("accounts_page", saved=saved.account_id), code=303)

    def category_options():
        """Auswahl für den Kategoriefilter; ohne Kernfunktion leer."""
        if not categories_available():
            return ()
        try:
            return tuple((item.category_id, item.name) for item in all_categories()[0])
        except ApplicationError:
            return ()

    def instrument_names():
        """Name und Logo je Instrument (Stammdaten sind klein; alle Seiten über den Vertrag)."""
        return {item.instrument_id: (item.name, url_for("instrument_logo", isin=normalize_isin(item.isin)) if normalize_isin(item.isin) else None)
                for item in all_pages(workflow.list_instruments)}

    @app.get("/transactions")
    def transactions_page():
        """Alle Buchungen: Suche, Filter, Sortierung und Seiten ausschließlich über search_transactions(Search)."""
        filters = filter_from_args(request.args)
        cursor = request.args.get("cursor") or None
        accounts = {item.account_id: item for item in all_accounts()}
        instruments = instrument_names()
        # 30.11.2026: Filter (htmx) und Nachladen fordern nur den Ergebnisbereich an; Formularoptionen entfallen dann.
        partial = htmx_target() in {"transaction-results", "transaction-list"}
        template = "_transaction_results.html" if partial else "transactions.html"
        context = {
            "filters": filters, "rows": (), "next_cursor": None, "error": None, "is_continuation": cursor is not None, "total_count": None,
            "partial": partial, "branch": branch, "commit": commit, "profile": profile,
        }
        if not partial:
            context.update({
                "account_options": tuple((item.account_id, item.name + ("" if item.active else " (deaktiviert)"))
                                         for item in sorted(accounts.values(), key=lambda value: (not value.active, value.name.casefold()))),
                "instrument_options": tuple(sorted(((key, value[0]) for key, value in instruments.items()), key=lambda value: value[1].casefold())),
                "kind_options": tuple(KIND_LABELS.items()),
                "completeness_options": tuple(COMPLETENESS_LABELS.items()),
                "category_options": category_options(),
            })
        try:
            page = workflow.search_transactions(search_from_filter(filters, cursor))
        except (FilterInputError, ValueError) as error:
            context["error"] = f"Filter ungültig: {error}"
            return render_template(template, **context), 400
        except ApplicationError as error:
            stale = error.code == ErrorCode.STALE_REVISION
            context["error"] = "Buchungen haben sich geändert; bitte von vorn laden." if stale else error.message
            return render_template(template, **context), 409 if stale else 400
        context["rows"] = tuple({
            "event_id": item.event_id,
            "date": item.booking_date.isoformat(),
            "kind": KIND_LABELS.get(item.kind, item.kind),
            "description": short_description(item.description, item.kind)[0],
            "accounts": tuple(accounts[value].name if value in accounts else f"Konto {value[:8]}" for value in item.account_ids),
            "instruments": tuple(instruments.get(value, (f"Instrument {value[:8]}", None)) for value in item.instrument_ids),
            # Mengen erscheinen nur, wenn sie genau einem Instrument zugeordnet sind.
            "amount": ((f"{item.amount.text} {item.currency}" if item.amount else f"Unbekannt {item.currency}") if item.currency
                       else "siehe Details"),
            "quantity": f"{item.quantity.text} Stück" if item.quantity is not None else None,
            "tone": amount_tone(item.amount.text) if item.amount and item.currency else "",
            "counterparty": getattr(item, "counterparty", None), "purpose": getattr(item, "purpose", None),
            "category": category_label(item),
            "status_details": completeness_details(item),
            "status_code": item.completeness,
            "status": COMPLETENESS_LABELS.get(item.completeness, item.completeness),
            "status_tone": COMPLETENESS_TONES.get(item.completeness, "neutral"),
            "active": item.active,
        } for item in page.items)
        context["next_cursor"] = page.next_cursor
        # V10-71: Trefferzahl zum Filter aus dem Kern; ohne Feld keine Anzeige.
        context["total_count"] = getattr(page, "total_count", None)
        context["amount_totals"] = tuple((amount.text, currency) for currency, amount in getattr(page, "amount_totals", ()))
        if not filters.active and context["total_count"] is not None:
            g.booking_count = context["total_count"]  # ungefiltert = Gesamtzahl für die Navigation, keine zweite Abfrage
        return render_template(template, **context)

    EXPORT_LIMIT = 100_000

    @app.get("/transactions/export")
    def export_transactions():
        """V10-36: alle Treffer des aktuellen Filters über alle Seiten (Cursor des Kerns), nicht nur die geladenen.

        ``format=csv`` als Datei (Semikolon, UTF-8 mit BOM), sonst Tabulatortext für die Zwischenablage.
        Beträge als exakter Dezimaltext; unbekannt bleibt „Unbekannt“.
        """
        filters = filter_from_args(request.args)
        accounts = {item.account_id: item.name for item in all_accounts()}
        instruments = instrument_names()
        header = ("Datum", "Art", "Beschreibung", "Konten", "Wertpapiere", "Betrag", "Währung", "Menge", "Gegenpartei",
                  "Verwendungszweck", "Kategorie", "Status")
        rows, cursor = [], None
        try:
            while True:
                page = workflow.search_transactions(dataclass_replace(search_from_filter(filters, cursor), limit=500))
                for item in page.items:
                    category = category_label(item)
                    rows.append((
                        item.booking_date.isoformat(), KIND_LABELS.get(item.kind, item.kind),
                        short_description(item.description, item.kind)[0] or "",
                        ", ".join(accounts.get(value, value) for value in item.account_ids),
                        ", ".join(instruments.get(value, (value, None))[0] for value in item.instrument_ids),
                        (item.amount.text if item.amount else "Unbekannt") if item.currency else "",
                        item.currency or "", item.quantity.text if item.quantity is not None else "",
                        getattr(item, "counterparty", None) or "", getattr(item, "purpose", None) or "",
                        category["name"] if category else "", COMPLETENESS_LABELS.get(item.completeness, item.completeness),
                    ))
                cursor = page.next_cursor
                if cursor is None or len(rows) >= EXPORT_LIMIT:
                    break
        except (FilterInputError, ValueError) as error:
            abort(400, description=f"Filter ungültig: {error}")
        except ApplicationError as error:
            if error.code == ErrorCode.STALE_REVISION:
                abort(409, description="Buchungen haben sich während des Exports geändert; bitte erneut versuchen.")
            abort(400, description=error.message)
        buffer = io.StringIO()
        csv_file = request.args.get("format") == "csv"
        writer = csv.writer(buffer, delimiter=";" if csv_file else "\t", lineterminator="\r\n")
        writer.writerow(header)
        writer.writerows(rows)
        if csv_file:
            return Response("\ufeff" + buffer.getvalue(), mimetype="text/csv; charset=utf-8",
                            headers={"Content-Disposition": "attachment; filename=buchungen.csv", "Cache-Control": "no-store"})
        return Response(buffer.getvalue(), mimetype="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})

    @app.get("/transactions/<event_id>")
    def transaction_detail(event_id: str):
        try:
            detail = workflow.get_transaction(event_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        summary = detail.summary
        description, whole_document = short_description(summary.description, summary.kind)
        original_text = (summary.description or "").strip()
        accounts = {item.account_id: item.name for item in all_accounts()}
        instruments = instrument_names()
        positions = []
        for account_id, unit, value, currency, effective in detail.positions:
            instrument = None if currency else instruments.get(unit, (f"Instrument {unit[:8]}", None))
            text = value.text if value is not None else "Unbekannt"
            positions.append({
                "account_id": account_id, "account": accounts.get(account_id, f"Konto {account_id[:8]}"),
                "unit": currency or "", "instrument": instrument[0] if instrument else None,
                "logo_url": instrument[1] if instrument else None,
                "amount": text, "tone": amount_tone(text) if currency else "",
                "date": effective.isoformat() if effective else "Unbekannt",
            })
        documents = []
        for document_id in detail.source_document_ids:
            try:
                name = workflow.get_document_metadata(document_id).name
            except ApplicationError:
                name = f"Beleg {document_id[:8]} (nicht verfügbar)"
            documents.append({"document_id": document_id, "name": name})
        referrer = request.referrer or ""
        back = urlsplit(referrer)
        back_url = (back.path + (f"?{back.query}" if back.query else "")
                    if back.netloc == request.host and back.path == url_for("transactions_page") else url_for("transactions_page"))
        return render_template(
            "transaction.html",
            summary={
                "date": summary.booking_date.isoformat(), "kind": KIND_LABELS.get(summary.kind, summary.kind),
                "description": description,
                "amount": ((f"{summary.amount.text} {summary.currency}" if summary.amount else f"Unbekannt {summary.currency}")
                           if summary.currency else "keine eindeutige Geldsumme – siehe Positionen"),
                "quantity": f"{summary.quantity.text} Stück" if summary.quantity is not None else None,
                "tone": amount_tone(summary.amount.text) if summary.amount and summary.currency else "",
                "status_code": summary.completeness, "status": COMPLETENESS_LABELS.get(summary.completeness, summary.completeness),
                "status_tone": COMPLETENESS_TONES.get(summary.completeness, "neutral"), "active": summary.active,
                "counterparty": getattr(summary, "counterparty", None), "purpose": getattr(summary, "purpose", None),
            },
            positions=tuple(positions),
            acquisition_lots=tuple({"lot_id": lot_id, "quantity": quantity.text, "cost": cost.text if cost else "Unbekannt",
                                    "currency": currency or "", "date": acquired.isoformat() if acquired else "Unbekannt"}
                                   for lot_id, quantity, cost, currency, acquired in detail.acquisition_lots),
            sale_allocations=tuple({"lot_id": lot_id, "order": order, "quantity": quantity.text,
                                    "cost": cost.display(2) if cost else "Unbekannt",
                                    "proceeds": proceeds.display(2) if proceeds else "Unbekannt",
                                    "result": result.display(2) if result else "Unbekannt", "currency": currency or ""}
                                   for lot_id, order, quantity, cost, proceeds, result, currency in detail.sale_allocations),
            sale_review=detail.sale_review,
            components=tuple({"kind": kind, "amount": value.text if value is not None else "Unbekannt", "currency": currency or ""}
                             for kind, value, currency in detail.components),
            documents=tuple(documents), revision=detail.revision, back_url=back_url,
            instrument_links=tuple(
                {"instrument": instruments.get(instrument_id, (f"Instrument {instrument_id[:8]}", None))[0],
                 "instrument_url": url_for("instrument_detail", instrument_id=instrument_id),
                 "depot": (accounts.get(depot_id, f"Depot {depot_id[:8]}") if depot_id else None)}
                for instrument_id, depot_id in getattr(detail, "instrument_attributions", ())),
            original_text=original_text if original_text and original_text not in {summary.kind, description} else "",
            whole_document=whole_document,
            category=category_panel(event_id, summary),
            cash_flow=cash_flow_panel(event_id, summary),
            income_tax=income_tax_panel(event_id),
            status_details=completeness_details(summary),
            branch=branch, commit=commit, profile=profile,
        )

    # --- V10-65: Kategorien und Gegenparteiregeln (nur Anwendungsvertrag, keine eigene Zuordnungslogik) ---
    CATEGORY_SOURCE_LABELS = {"manual": "manuell", "rule": "Regel"}

    def categories_available() -> bool:
        return hasattr(workflow, "list_cash_flow_categories")

    def all_categories():
        """Alle Kategorien und gemeinsame Datenrevision der zuletzt gelesenen Seite."""
        items, cursor, revision = [], None, None
        while True:
            page = workflow.list_cash_flow_categories(cursor, 500)
            items.extend(page.items)
            revision = page.data_revision
            cursor = page.next_cursor
            if not cursor:
                return tuple(sorted(items, key=lambda value: value.name.casefold())), revision

    def category_label(item) -> dict | None:
        name = getattr(item, "category_name", None)
        if not name:
            return None
        source = getattr(item, "category_source", None)
        return {"name": name, "source_code": source or "", "source": CATEGORY_SOURCE_LABELS.get(source, source or "")}

    def safe_back(value: str, fallback: str) -> str:
        """Nur das Buchungsdetail als Rücksprung (kein offener Redirect)."""
        allowed = value.startswith("/transactions/") and "//" not in value and "\\" not in value and "?" not in value
        return value if allowed else fallback

    def render_unknown_quantities(*, error=None, status=200, saved=None):
        """Nutzerentscheidung 29.11.2026: Käufe ohne belegte Stückzahl; nachgetragen wird nur über resolve_unknown_quantities."""
        listing = None
        try:
            listing = workflow.list_unknown_quantity_purchases()
        except ApplicationError as failure:
            error = error or failure.message
        names = instrument_names()
        rows = tuple({
            "item": item,
            "depot": _account_label(workflow, item.depot_account_id),
            "instrument": names.get(item.instrument_id, (item.instrument_id, None))[0],
            "instrument_url": url_for("instrument_detail", instrument_id=item.instrument_id),
            "transaction_url": url_for("transaction_detail", event_id=item.event_id),
            "amount": _money_view(item.cash_amount, item.currency, signed=True),
        } for item in (listing.items if listing else ()))
        suggestions = sum(1 for row in rows if row["item"].suggested_quantity is not None)
        return render_template(
            "unknown_quantities.html", rows=rows, listing=listing, suggestions=suggestions, error=error,
            saved=request.args.get("saved", type=int) if saved is None else saved,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
            branch=branch, commit=commit, profile=profile), status

    @app.get("/depots/offene-stueckzahlen")
    def unknown_quantities_page():
        return render_unknown_quantities()

    @app.post("/depots/offene-stueckzahlen")
    def resolve_unknown_quantities_route():
        """Einzeln („row:<Vorgang>“), alle eingetragenen Werte oder alle Vorschläge; eingetragene Werte haben Vorrang."""
        mode = request.form.get("mode", "")
        try:
            expected = int(request.form["data_revision"])
            listing = workflow.list_unknown_quantity_purchases()
        except (KeyError, ValueError):
            return render_unknown_quantities(error="Nicht gespeichert: Datenstand fehlt oder ist ungültig.", status=400)
        except ApplicationError as failure:
            return render_unknown_quantities(error=f"Nicht gespeichert: {failure.message}", status=400)
        if listing.data_revision != expected:
            return render_unknown_quantities(error="Nicht gespeichert: Die Daten wurden inzwischen geändert; Liste und Vorschläge sind neu geladen.",
                                             status=409)
        entries, invalid = [], []
        selected = mode[4:] if mode.startswith("row:") else None
        for item in listing.items:
            if selected is not None and item.event_id != selected:
                continue
            raw = request.form.get(f"quantity_{item.event_id}", "").strip().replace(",", ".")
            if raw:
                try:
                    entries.append(UnknownQuantityEntry(item.event_id, ExactValue(canonical_decimal(raw))))
                except ValueError:
                    invalid.append(raw)
            elif (mode == "all_suggestions" or selected is not None) and item.suggested_quantity is not None:
                entries.append(UnknownQuantityEntry(item.event_id, item.suggested_quantity))
        if invalid:
            return render_unknown_quantities(error="Nicht gespeichert: keine gültige Stückzahl: " + ", ".join(invalid), status=400)
        if not entries:
            return render_unknown_quantities(error="Nicht gespeichert: Keine Stückzahl eingetragen und kein Vorschlag ausgewählt.", status=400)
        try:
            workflow.resolve_unknown_quantities(ResolveUnknownQuantities(tuple(entries), expected))
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            return render_unknown_quantities(error=f"Nicht gespeichert: {failure.message}", status=409 if stale else 400)
        return redirect(url_for("unknown_quantities_page", saved=len(entries)), code=303)

    def render_transfers(*, error=None, status=200, confirmed=None, bulk_confirmed=None, bulk_skipped=None,
                         ambiguous_confirmed=None, ambiguous_open=None):
        """V10: Übertragsvorschläge aus list_transfer_suggestions; bestätigt wird nur per classify_cash_flow."""
        page = None
        try:
            # Alle Vorschläge einmal lesen: Die Seite zeigt den Anfang, der Zuordnungsplan braucht sie vollständig.
            every = workflow.list_transfer_suggestions(TRANSFER_MAX_DAY_DIFFERENCE, TRANSFER_BULK_SUGGESTION_LIMIT)
            page = dataclass_replace(every, items=every.items[:TRANSFER_SUGGESTION_LIMIT],
                                     truncated=every.truncated or len(every.items) > TRANSFER_SUGGESTION_LIMIT)
        except ApplicationError as failure:
            error = error or failure.message
        rows = ()
        if page is not None:
            rows = tuple({
                "suggestion": item,
                "outflow_account": _account_label(workflow, item.outflow.account_id),
                "inflow_account": _account_label(workflow, item.inflow.account_id),
            } for item in page.items)
        ambiguous_plan = None
        if page is not None and any(item.ambiguous for item in page.items):
            ambiguous_plan = ambiguous_transfer_plan(every)
        confirmations = None
        if hasattr(workflow, "get_transfer_confirmation_summary"):
            try:
                confirmations = workflow.get_transfer_confirmation_summary()
            except ApplicationError as failure:
                error = error or failure.message
        return render_template(
            "transfers.html", rows=rows, page=page, error=error, confirmed=confirmed, confirmations=confirmations,
            cleared_pairs=request.args.get("cleared_pairs", type=int),
            bulk_confirmed=request.args.get("bulk_confirmed", type=int) if bulk_confirmed is None else bulk_confirmed,
            bulk_skipped=request.args.get("bulk_skipped", type=int) if bulk_skipped is None else bulk_skipped,
            bulk_transfer_count=sum(not item.ambiguous for item in page.items) if page is not None else 0,
            ambiguous_plan=ambiguous_plan,
            ambiguous_confirmed=(request.args.get("ambiguous_confirmed", type=int) if ambiguous_confirmed is None
                                 else ambiguous_confirmed),
            ambiguous_open=request.args.get("ambiguous_open", type=int) if ambiguous_open is None else ambiguous_open,
            max_day_difference=TRANSFER_MAX_DAY_DIFFERENCE, branch=branch, commit=commit, profile=profile,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
        ), status

    @app.get("/transfers")
    def transfers_page():
        return render_transfers(confirmed=request.args.get("confirmed") or None)

    # V10-126: Reiter der Belegzuordnung → (Status, Herkunft der Zuordnung).
    ASSIGNMENT_TABS = {"open": ("open", None), "auto": ("assigned", "auto"), "assigned": ("assigned", "manual"),
                       "dismissed": ("dismissed", None)}

    ASSIGNMENT_KIND_LABELS = {"BUY": "Wertpapierkauf", "SELL": "Wertpapierverkauf", "REDEMPTION": "Einlösung",
                              "DIVIDEND": "Ertrag/Dividende", "information": "Steuermitteilung"}

    def render_assignments(*, status=None, error=None, http_status=200, assigned=None, dismissed=None, released=None, retained=(),
                           refreshed=None, still_open=None):
        """V10-117: offene Belege aus list_document_assignments; verknüpft wird nur per assign_document."""
        status = status or request.args.get("status", "open")
        if status not in ASSIGNMENT_TABS:
            status = "open"
        page = None
        try:
            listed_status, assigned_by = ASSIGNMENT_TABS[status]
            page = workflow.list_document_assignments(listed_status, ASSIGNMENT_LIMIT, assigned_by)
        except ApplicationError as failure:
            error = error or failure.message
        rows = ()
        if page is not None:
            rows = tuple({
                "assignment": item,
                "account": _account_label(workflow, item.account_id),
                "kind_label": ASSIGNMENT_KIND_LABELS.get(item.kind, item.kind),
            } for item in page.items)
        return render_template(
            "assignments.html", rows=rows, page=page, status=status, error=error, assigned=assigned, dismissed=dismissed,
            released=released, retained=retained, refreshed=refreshed, still_open=still_open,
            branch=branch, commit=commit, profile=profile,
            csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
        ), http_status

    @app.get("/assignments")
    def assignments_page():
        return render_assignments(assigned=request.args.get("assigned") or None, dismissed=request.args.get("dismissed") or None,
                                  released=request.args.get("released") or None,
                                  refreshed=request.args.get("refreshed"), still_open=request.args.get("still_open"))

    @app.post("/assignments/refresh")
    def refresh_assignments_route():
        """„Vorschläge aktualisieren“: automatische Zuordnung offener Belege erneut ausführen (Regeln im Kern)."""
        try:
            result = workflow.refresh_document_assignments()
        except ApplicationError as failure:
            return render_assignments(error=f"Vorschläge nicht aktualisiert: {failure.message}", http_status=400)
        return redirect(url_for("assignments_page", refreshed=result.get("zugeordnet", 0), still_open=result.get("offen", 0)), code=303)

    @app.post("/assignments/release")
    def release_assignments_route():
        """V10-126: ausgewählte oder alle Zuordnungen lösen; Regeln und Rücknahme ausschließlich im Kern."""
        mode = request.form.get("mode", "")
        tab = request.form.get("tab", "assigned")
        tab = tab if tab in {"auto", "assigned"} else "assigned"
        selected = tuple(dict.fromkeys(value.strip() for value in request.form.getlist("assignment_id") if value.strip()))
        if mode not in {"selected", "all"}:
            return render_assignments(status=tab, error="Zuordnung nicht aufgelöst: unbekannte Aktion.", http_status=400)
        if mode == "selected" and not selected:
            return render_assignments(status=tab, error="Keine Zuordnung ausgewählt.", http_status=400)
        try:
            expected = int(request.form["data_revision"])
            result = workflow.release_document_assignments(ReleaseDocumentAssignments(
                expected, () if mode == "all" else selected, mode == "all",
                ASSIGNMENT_TABS[tab][1] if mode == "all" else None))
        except (KeyError, ValueError):
            return render_assignments(status=tab, error="Zuordnung nicht aufgelöst: Datenstand fehlt.", http_status=400)
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Die Daten haben sich inzwischen geändert; die Liste ist neu geladen." if stale else failure.message
            return render_assignments(status=tab, error=f"Zuordnung nicht aufgelöst: {message}", http_status=409 if stale else 400)
        if result.retained:
            names = {item.assignment_id: item.document_name
                     for item in workflow.list_document_assignments("assigned", ASSIGNMENT_LIMIT).items}
            return render_assignments(status=tab, released=str(len(result.released_assignment_ids)),
                                      retained=tuple((names.get(assignment_id, assignment_id), reason)
                                                     for assignment_id, reason in result.retained))
        return redirect(url_for("assignments_page", status=tab, released=len(result.released_assignment_ids)), code=303)

    @app.post("/assignments/assign")
    def assign_document_route():
        assignment_id = request.form.get("assignment_id", "").strip()
        event_id = request.form.get("event_id", "").strip()
        try:
            expected = int(request.form["expected_revision"])
            workflow.assign_document(AssignDocument(assignment_id, event_id, expected,
                                                    separate_purchase=request.form.get("separate_purchase") == "1"))
        except (KeyError, ValueError):
            return render_assignments(error="Beleg nicht zugeordnet: Zielbuchung oder Revision fehlt.", http_status=400)
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Der Beleg wurde inzwischen geändert; die Liste ist neu geladen." if stale else failure.message
            return render_assignments(error=f"Beleg nicht zugeordnet: {message}", http_status=409 if stale else 400)
        return redirect(url_for("assignments_page", assigned=assignment_id), code=303)

    @app.post("/assignments/dismiss")
    def dismiss_document_route():
        assignment_id = request.form.get("assignment_id", "").strip()
        try:
            expected = int(request.form["expected_revision"])
            workflow.dismiss_document_assignment(DismissDocumentAssignment(assignment_id, expected))
        except (KeyError, ValueError):
            return render_assignments(error="Beleg nicht verworfen: Revision fehlt.", http_status=400)
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Der Beleg wurde inzwischen geändert; die Liste ist neu geladen." if stale else failure.message
            return render_assignments(error=f"Beleg nicht verworfen: {message}", http_status=409 if stale else 400)
        return redirect(url_for("assignments_page", dismissed=assignment_id), code=303)

    @app.post("/transfers/confirm")
    def confirm_transfer():
        outflow = request.form.get("outflow_event_id", "").strip()
        inflow = request.form.get("inflow_event_id", "").strip()
        try:
            expected = int(request.form["data_revision"])
            workflow.classify_cash_flow(CashFlowClassificationInput(outflow, "internal_transfer", expected, inflow))
        except (KeyError, ValueError):
            return render_transfers(error="Übertrag nicht verknüpft: Vorgänge oder Datenstand fehlen.", status=400)
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Die Daten wurden inzwischen geändert; Vorschläge sind neu geladen." if stale else failure.message
            return render_transfers(error=f"Übertrag nicht verknüpft: {message}", status=409 if stale else 400)
        return redirect(url_for("transfers_page", confirmed=outflow), code=303)

    @app.post("/transfers/confirm-all")
    def confirm_all_transfers():
        """Verknüpft alle aktuell eindeutigen Übertragsvorschläge; mehrdeutige bleiben unverändert offen."""
        try:
            expected = int(request.form["data_revision"])
            page = workflow.list_transfer_suggestions(TRANSFER_MAX_DAY_DIFFERENCE, TRANSFER_BULK_SUGGESTION_LIMIT)
        except (KeyError, ValueError):
            return render_transfers(error="Überträge nicht angenommen: Datenrevision fehlt oder ist ungültig.", status=400)
        except ApplicationError as failure:
            return render_transfers(error=f"Überträge nicht angenommen: {failure.message}", status=400)
        if page.data_revision != expected:
            return render_transfers(error="Überträge nicht angenommen: Daten haben sich geändert; bitte die Vorschläge neu prüfen.", status=409)
        if page.truncated:
            return render_transfers(error="Überträge nicht angenommen: Es gibt mehr als 10.000 Vorschläge. Bitte die Auswahl eingrenzen und erneut prüfen.", status=409)
        eligible = tuple(item for item in page.items if not item.ambiguous)
        skipped = sum(item.ambiguous for item in page.items)
        confirmed_count = 0
        try:
            revision = expected
            for item in eligible:
                workflow.classify_cash_flow(CashFlowClassificationInput(
                    item.outflow.event_id, "internal_transfer", revision, item.inflow.event_id,
                ))
                confirmed_count += 1
                if confirmed_count < len(eligible):
                    revision = workflow.get_transfer_confirmation_summary().data_revision
        except ApplicationError as failure:
            return render_transfers(
                error=f"{confirmed_count} Übertrag(e) wurden verknüpft; danach abgebrochen: {failure.message}",
                status=409 if failure.code == ErrorCode.STALE_REVISION else 400,
                bulk_confirmed=confirmed_count, bulk_skipped=skipped,
            )
        return redirect(url_for("transfers_page", bulk_confirmed=confirmed_count, bulk_skipped=skipped), code=303)

    @app.post("/transfers/confirm-ambiguous")
    def confirm_ambiguous_transfers():
        """Verknüpft die eindeutig auflösbaren mehrdeutigen Vorschläge (Kern: plan_ambiguous_transfers, Nutzerentscheidung
        10. Dezember 2026 „Nur eindeutige“); Gruppen mit mehreren gleich guten Zuordnungen bleiben offen."""
        try:
            expected = int(request.form["data_revision"])
            plan = workflow.plan_ambiguous_transfers(TRANSFER_MAX_DAY_DIFFERENCE, TRANSFER_BULK_SUGGESTION_LIMIT)
        except (KeyError, ValueError):
            return render_transfers(error="Mehrdeutige Überträge nicht verknüpft: Datenrevision fehlt oder ist ungültig.", status=400)
        except ApplicationError as failure:
            return render_transfers(error=f"Mehrdeutige Überträge nicht verknüpft: {failure.message}", status=400)
        if plan.data_revision != expected:
            return render_transfers(error="Mehrdeutige Überträge nicht verknüpft: Daten haben sich geändert; bitte die Vorschläge neu prüfen.",
                                    status=409)
        if plan.truncated:
            return render_transfers(error="Mehrdeutige Überträge nicht verknüpft: Es gibt mehr als 10.000 Vorschläge. Bitte die Auswahl eingrenzen und erneut prüfen.",
                                    status=409)
        confirmed_count = 0
        try:
            revision = expected
            for item in plan.pairs:
                workflow.classify_cash_flow(CashFlowClassificationInput(
                    item.outflow.event_id, "internal_transfer", revision, item.inflow.event_id,
                ))
                confirmed_count += 1
                if confirmed_count < len(plan.pairs):
                    revision = workflow.get_transfer_confirmation_summary().data_revision
        except ApplicationError as failure:
            return render_transfers(
                error=f"{confirmed_count} mehrdeutige(r) Übertrag/Überträge wurden verknüpft; danach abgebrochen: {failure.message}",
                status=409 if failure.code == ErrorCode.STALE_REVISION else 400,
                ambiguous_confirmed=confirmed_count, ambiguous_open=plan.open_group_count,
            )
        return redirect(url_for("transfers_page", ambiguous_confirmed=confirmed_count,
                                ambiguous_open=plan.open_group_count), code=303)

    @app.post("/transfers/clear-all")
    def clear_all_transfers():
        """V10-112: alle bestätigten Übertragspaare atomar im Kern aufheben (clear_all_transfer_confirmations)."""
        if not hasattr(workflow, "clear_all_transfer_confirmations"):
            abort(501, description="Alle Bestätigungen aufheben ist im Datenkern noch nicht verfügbar.")
        try:
            expected = int(request.form["expected_data_revision"])
        except (KeyError, ValueError):
            return render_transfers(error="Nichts aufgehoben: Datenstand fehlt.", status=400)
        try:
            cleared = workflow.clear_all_transfer_confirmations(expected)
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Die Daten wurden inzwischen geändert; bitte erneut prüfen." if stale else failure.message
            return render_transfers(error=f"Nichts aufgehoben: {message}", status=409 if stale else 400)
        return redirect(url_for("transfers_page", cleared_pairs=cleared), code=303)

    @app.get("/categories")
    def categories_page():
        """Adresse bis V10-429; Kategorien und Regeln stehen im Haushaltsbuch."""
        return redirect(url_for("household_page", ansicht="kategorien"))

    @app.post("/categories/rules")
    def save_category_rule():
        """Regel für genau diesen Empfänger aus dem Buchungsdetail."""
        if not categories_available():
            abort(501, description="Kategorien sind im Datenkern noch nicht verfügbar.")
        back = safe_back(request.form.get("return_to", ""), url_for("categories_page"))
        try:
            workflow.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
                request.form.get("counterparty", "").strip(), request.form.get("category_id", "").strip(), None))
        except (ApplicationError, ValueError) as failure:
            reason = failure.message if isinstance(failure, ApplicationError) else "Empfänger und Kategorie angeben."
            return redirect(f"{back}?{urlencode({'category_error': f'Regel nicht gespeichert: {reason}'})}", code=303)
        return redirect(f"{back}?rule_saved=1", code=303)  # Gegenpartei nicht in die URL

    @app.post("/transactions/<event_id>/category")
    def assign_category(event_id: str):
        if not categories_available():
            abort(501, description="Kategorien sind im Datenkern noch nicht verfügbar.")
        try:
            expected = int(request.form.get("expected_data_revision", ""))
            command = AssignCashFlowCategory(event_id, request.form.get("category_id", "").strip() or None, expected)
        except ValueError:
            abort(400, description="Ungültiger Datenstand")
        try:
            workflow.assign_cash_flow_category(command)
        except ApplicationError as failure:
            if failure.code == ErrorCode.NOT_FOUND:
                abort(404, description=failure.message)
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Die Daten haben sich inzwischen geändert; bitte Seite neu laden und erneut zuordnen." if stale else failure.message
            return redirect(url_for("transaction_detail", event_id=event_id, category_error=message), code=303)
        return redirect(url_for("transaction_detail", event_id=event_id, category_saved=1), code=303)

    # --- V10-112: manuelle Zahlungsstrom-Einordnung anzeigen und aufheben (Regeln nur im Kern) ---
    CASH_FLOW_LABELS = {"external_inflow": "Externer Zufluss", "external_outflow": "Externer Abfluss",
                        "internal_transfer": "Interner Übertrag", "income": "Ertrag", "expense": "Aufwand", "unknown": "Nicht eingeordnet"}

    def cash_flow_panel(event_id: str, summary):
        """Nur Anzeige der Kerneinordnung; Aufheben nur bei manueller Einordnung und mit Datenstand."""
        if summary.currency is None or not hasattr(workflow, "clear_cash_flow_classification"):
            return None
        code = getattr(summary, "cash_flow_classification", "unknown") or "unknown"
        source = getattr(summary, "cash_flow_source", None)
        return {
            "label": CASH_FLOW_LABELS.get(code, code), "code": code, "manual": source == "manual",
            "source": {"manual": "manuell bestätigt", "import": "aus dem Import"}.get(source or "", ""),
            "pair_event_id": getattr(summary, "transfer_pair_event_id", None),
            "data_revision": current_data_revision(0), "event_id": event_id,
            "cleared": request.args.get("classification_cleared") == "1",
            "error": request.args.get("classification_error"),
            "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
        }

    def income_tax_panel(event_id: str):
        """Steuer zum Ertrag (Brückenregel 19.11.2026): nur für Erträge; Bestätigung nur ohne Abrechnung/Steuermitteilung."""
        if not hasattr(workflow, "get_income_tax_status"):
            return None
        try:
            status = workflow.get_income_tax_status(event_id)
        except ApplicationError:
            return None
        if not status.is_income:
            return None
        return {"status": status, "error": request.args.get("tax_error"), "saved": request.args.get("tax_saved"),
                "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))}

    @app.post("/transactions/<event_id>/income-tax")
    def set_income_tax(event_id: str):
        """„Keine Steuer einbehalten“ bestätigen (confirm=1) oder Bestätigung aufheben (confirm=0)."""
        try:
            confirmed = request.form.get("confirm") == "1"
            workflow.set_income_tax_confirmation(event_id, confirmed, int(request.form.get("expected_data_revision", "")))
        except ValueError:
            abort(400, description="Ungültiger Datenstand")
        except ApplicationError as failure:
            if failure.code == ErrorCode.NOT_FOUND:
                abort(404, description=failure.message)
            message = ("Die Daten haben sich inzwischen geändert; bitte Seite neu laden und erneut speichern."
                       if failure.code == ErrorCode.STALE_REVISION else failure.message)
            return redirect(url_for("transaction_detail", event_id=event_id, tax_error=message, _anchor="income-tax"), code=303)
        return redirect(url_for("transaction_detail", event_id=event_id, tax_saved="1" if confirmed else "0",
                                _anchor="income-tax"), code=303)

    @app.post("/transactions/<event_id>/clear-classification")
    def clear_classification(event_id: str):
        if not hasattr(workflow, "clear_cash_flow_classification"):
            abort(501, description="Einordnung aufheben ist im Datenkern noch nicht verfügbar.")
        try:
            command = ClearCashFlowClassificationInput(event_id, int(request.form.get("expected_data_revision", "")))
        except ValueError:
            abort(400, description="Ungültiger Datenstand")
        try:
            workflow.clear_cash_flow_classification(command)
        except ApplicationError as failure:
            if failure.code == ErrorCode.NOT_FOUND:
                abort(404, description=failure.message)
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Die Daten haben sich inzwischen geändert; bitte Seite neu laden und erneut aufheben." if stale else failure.message
            return redirect(url_for("transaction_detail", event_id=event_id, classification_error=message, _anchor="cash-flow"), code=303)
        return redirect(url_for("transaction_detail", event_id=event_id, classification_cleared=1, _anchor="cash-flow"), code=303)

    def category_panel(event_id: str, summary):
        """Kategorie im Buchungsdetail: aktuelle Zuordnung, Auswahl und Regelvorschlag aus der Gegenpartei."""
        if not categories_available():
            return None
        try:
            categories, revision = all_categories()
        except ApplicationError as failure:
            return {"error": failure.message, "categories": (), "current": None}
        return {
            "error": request.args.get("category_error"), "saved": request.args.get("category_saved") == "1",
            "rule_saved": request.args.get("rule_saved"),
            "categories": categories, "data_revision": revision, "current": category_label(summary),
            "current_id": getattr(summary, "category_id", None), "manual": getattr(summary, "category_source", None) == "manual",
            "counterparty": getattr(summary, "counterparty", None),
            "has_cash": summary.currency is not None,
            "return_to": url_for("transaction_detail", event_id=event_id),
            "event_id": event_id, "csrf_token": session.setdefault("v10_csrf_token", secrets.token_urlsafe(32)),
        }

    # --- V10-70/23/24: Steuerbezüge und Freistellungsaufträge (Rechnung nur im Kern) ---
    def tax_available() -> bool:
        return hasattr(workflow, "list_tax_subjects")

    def account_names() -> dict[str, str]:
        return {account.account_id: account.name for account in all_accounts()}

    def tax_csrf() -> str:
        return session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))

    TAX_LABELS = {
        ("tax", "CAPITAL_GAINS_TAX"): "Kapitalertragsteuer", ("tax", "SOLIDARITY_SURCHARGE"): "Solidaritätszuschlag",
        ("tax", "CHURCH_TAX"): "Kirchensteuer", ("gross", "gross_amount"): "Erträge brutto",
        ("tax", "WITHHOLDING_TAX"): "Ausländische Quellensteuer", ("tax", "TOTAL_WITHHOLDING"): "Einbehaltene Steuern gesamt",
        ("tax", "TRANSACTION_TAX"): "Finanztransaktionssteuer",
        ("other", "creditable_foreign_tax"): "Anrechenbare ausländische Quellensteuer",
        ("other", "actually_withheld_tax"): "Abgeführte Steuern laut Beleg",
        ("other", "printed_exchange_rate"): "Devisenkurs laut Beleg (Fremdwährung je EUR)",
        ("other", "taxable_amount"): "Steuerbemessungsgrundlage",
        ("other", "assessment_basis"): "Bemessungsgrundlage vor Verlustverrechnung",
        ("other", "exemption_order_used"): "In Anspruch genommener Freistellungsauftrag",
        ("other", "loss_offset_used"): "Verlustverrechnung", ("other", "distributions"): "Ausschüttungen",
        ("other", "advance_before_partial_exemption"): "Vorabpauschale vor Teilfreistellung",
        ("other", "stated_tax_liability"): "Ausgewiesene Steuerschuld",
        ("other", "gross_income"): "Ertrag brutto laut Steuermitteilung",
        ("other", "issuer_withheld_capital_gains_tax"): "Vom Emittenten einbehaltene KapESt",
        ("other", "issuer_withheld_solidarity_surcharge"): "Vom Emittenten einbehaltener Solidaritätszuschlag",
    }
    TAX_STATE_COLUMNS = (("exemption_available_after", "Freistellungsauftrag verfügbar"),
                         ("capital_gains_tax_after", "KapESt bisher"), ("solidarity_surcharge_after", "Soli bisher"),
                         ("church_tax_after", "KiSt bisher"), ("other_balance_after", "Verrechnung sonstige"),
                         ("stock_balance_after", "Verrechnung Aktien"))
    TAX_HINTS = {
        ("other", "taxable_amount"): "Bei Mitteilungen mit Freistellungsauftrag liefert der Parser derzeit den Wert vor Freistellung.",
        ("other", "exemption_order_used"): "Summe der Einzelbelege; Vorabpauschalen und Belege ohne Buchung zählen nicht mit – maßgeblich ist der Jahresstand der Bank.",
        ("other", "assessment_basis"): "Nur soweit belegt. Bei comdirect-Zinsabschlüssen wird der Bruttozins übernommen, wenn er mit dem eingelesenen Steuerbetrag übereinstimmt.",
        ("other", "creditable_foreign_tax"): "Steuerwert der Bank laut Beleg, keine Zahlung; wird später gegen KapSt verrechnet.",
        ("other", "actually_withheld_tax"): "Gesamtbetrag laut Beleg; KapESt, Soli und Quellensteuer werden einzeln gezeigt. KiSt bleibt im Gesamtbetrag enthalten, wird aber nicht separat angezeigt.",
    }
    TAX_GROUPS = (("tax", "Einbehaltene Steuern", ("tax",)), ("details", "Erträge und Steuerdetails", ("gross", "other")),
                  ("advance", "Vorabpauschale", ("advance_tax", "advance_detail")))
    MONTH_NAMES = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
    TAX_COLUMNS = (("other", "taxable_amount"), ("other", "exemption_order_used"), ("tax", "CAPITAL_GAINS_TAX"),
                   ("tax", "SOLIDARITY_SURCHARGE"), ("tax", "WITHHOLDING_TAX"),
                   ("other", "actually_withheld_tax"),
                   ("other", "issuer_withheld_capital_gains_tax"), ("other", "issuer_withheld_solidarity_surcharge"))
    TAX_ADVANCE_COLUMNS = (("advance_detail", "advance_before_partial_exemption"),
                           ("advance_detail", "assessment_basis"), ("advance_detail", "exemption_order_used"),
                           ("advance_detail", "taxable_amount"),
                           ("advance_tax", "CAPITAL_GAINS_TAX"), ("advance_tax", "SOLIDARITY_SURCHARGE"))
    TAX_ADVANCE_LABELS = {("advance_detail", "assessment_basis"): "Steuerbemessungsgrundlage vor Verlustverrechnung",
                          ("advance_detail", "taxable_amount"): "Steuerpflichtig nach Freistellung/Verlustverrechnung"}
    TAX_SHORT = {"taxable_amount": "Steuerliche Bemessungsgrundlage", "exemption_order_used": "Freistellungsauftrag genutzt", "CAPITAL_GAINS_TAX": "KapESt",
                 "SOLIDARITY_SURCHARGE": "Soli", "CHURCH_TAX": "KiSt", "actually_withheld_tax": "abgeführt",
                 "issuer_withheld_capital_gains_tax": "Emittenten-KapESt", "issuer_withheld_solidarity_surcharge": "Emittenten-Soli",
                 "WITHHOLDING_TAX": "Quellensteuer", "advance_before_partial_exemption": "Vorabpauschale"}
    TAX_KIND_LABELS = {"DIVIDEND": "Ertrag/Dividende", "INTEREST": "Zinsen", "SELL": "Verkauf", "BUY": "Kauf",
                       "REDEMPTION": "Einlösung", "CASH_BOOKING": "Geldbuchung"}

    def exact_money(value, currency) -> str | None:
        """Belegwert ohne Rundung in deutscher Schreibweise."""
        if value is None:
            return None
        symbol = neu_view.CURRENCY_SYMBOLS.get(currency, currency or "")
        return f"{neu_view.de_number(value.text, min_decimals=2)}\u00a0{symbol}".strip()

    def tax_year_view(year: int, tax_subject_id: str | None = None) -> dict:
        """V10-129: Steuerjahr ausschließlich aus get_tax_year_overview; Vorlage zeigt nur an."""
        view = {"year": year, "error": None, "groups": (), "notices": (), "advance": (), "truncated": False,
                "bank_states": (), "state_columns": (),
                "columns": tuple(TAX_SHORT.get(subtype, subtype) for _type, subtype in TAX_COLUMNS),
                "advance_columns": tuple(TAX_ADVANCE_LABELS.get((component_type, subtype), TAX_SHORT.get(subtype, subtype))
                                          for component_type, subtype in TAX_ADVANCE_COLUMNS)}
        getter = getattr(workflow, "get_tax_year_overview", None)
        if getter is None:
            return view
        try:
            overview = getter(year, tax_subject_id)
        except ApplicationError as failure:
            view["error"] = failure.message
            return view
        completeness = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}
        instrument_types = {}
        instrument_lister = getattr(workflow, "list_instruments", None)
        needs_instrument_types = any(notice.kind == "DIVIDEND" and len(notice.instrument_ids) == 1
                                      for notice in overview.notices)
        if instrument_lister is not None and needs_instrument_types:
            try:
                masters = _request_memo("instrument_masters", None,
                                        lambda: {item.instrument_id: item for item in all_pages(instrument_lister)})
                instrument_types = {key: item.asset_type.casefold() for key, item in masters.items()}
            except ApplicationError:
                pass
        groups = []
        for key, title, types in TAX_GROUPS:
            lines = []
            for total in overview.totals:
                if total.component_type not in types:
                    continue
                label_key = ("tax" if total.component_type == "advance_tax" else "other" if total.component_type == "advance_detail"
                             else total.component_type, total.subtype)
                lines.append({
                    "label": TAX_LABELS.get(label_key, total.subtype or total.component_type), "hint": TAX_HINTS.get(label_key),
                    "amount": exact_money(total.amount, total.currency) or "unbekannt",
                    "count": total.count, "completeness": completeness.get(total.completeness, total.completeness),
                    "flag": total.completeness != "complete",
                })
            # Durchgehend unbekannte Positionen als Hinweis statt als Tabellenzeile (bleiben sichtbar, nie 0).
            missing = tuple(line["label"] for line in lines if line["completeness"] == "unbekannt" and line["amount"] == "unbekannt")
            shown = tuple(line for line in lines if line["label"] not in missing)
            if lines:
                groups.append({"key": key, "title": title, "lines": shown, "missing": missing})
        view["groups"] = tuple(groups)
        cache = {}

        def cell(components, wanted):
            found = [value for value in components if (value.component_type, value.subtype) == wanted]
            if not found:
                return "–"
            if any(value.amount is None for value in found):
                return "unbekannt"
            return " · ".join(exact_money(value.amount, value.currency) for value in found)

        def taxable_basis_cell(notice):
            wanted = ("other", "taxable_amount")
            direct = [value for value in notice.components if (value.component_type, value.subtype) == wanted]
            if direct and all(value.amount is not None for value in direct):
                return cell(notice.components, wanted)
            # Baader liefert die ausdrücklich benannte Bemessungsgrundlage unter diesem Parserfeld.
            printed_basis = [value for value in notice.components
                             if (value.component_type, value.subtype) == ("other", "taxable_basis")]
            if printed_basis and all(value.amount is not None for value in printed_basis):
                return cell(notice.components, ("other", "taxable_basis"))
            # Bei einer einzelnen Aktiendividende ohne ausgewiesene Basis gilt der Bruttoertrag als Anzeige-Fallback.
            # Die Kennzeichnung hält den Unterschied zu einem direkt ausgelesenen Belegwert sichtbar.
            if notice.kind == "DIVIDEND" and len(notice.instrument_ids) == 1 \
                    and instrument_types.get(notice.instrument_ids[0]) == "stock":
                gross = [value for value in notice.components
                         if (value.component_type, value.subtype) == ("other", "gross_income")]
                if len(gross) == 1 and gross[0].amount is not None:
                    return f"{exact_money(gross[0].amount, gross[0].currency)} (aus Bruttoertrag)"
            return cell(notice.components, wanted)

        view["notices"] = tuple({
            "date": f"{notice.booking_date:%d.%m.%Y}", "url": url_for("transaction_detail", event_id=notice.event_id),
            "instruments": tuple({"label": instrument_label(value, cache)[0],
                                  "url": url_for("neu_security_page", instrument_id=value)}
                                 for value in notice.instrument_ids),
            "kind": TAX_KIND_LABELS.get(notice.kind, notice.kind),
            "cells": tuple(taxable_basis_cell(notice) if wanted == ("other", "taxable_amount")
                           else cell(notice.components, wanted) for wanted in TAX_COLUMNS),
            "documents": tuple(url_for("open_document", document_id=value) for value in notice.document_ids),
        } for notice in overview.notices)
        view["notice_accounts"] = tuple(notice.account_ids for notice in overview.notices)
        accounts = {account.account_id: account.name for account in all_accounts()}
        view["advance"] = tuple({
            "date": f"{entry.accrual_date:%d.%m.%Y}" if entry.accrual_date else "unbekannt",
            "instrument": instrument_label(entry.instrument_id, cache)[0],
            "instrument_url": url_for("neu_security_page", instrument_id=entry.instrument_id),
            "depot": accounts.get(entry.depot_account_id, "Depot offen") if entry.depot_account_id else "Depot offen",
            "cells": tuple(cell(entry.components, wanted) for wanted in TAX_ADVANCE_COLUMNS),
            "document": url_for("open_document", document_id=entry.document_id) if entry.document_id else None,
        } for entry in overview.advance_taxes)
        view["truncated"] = overview.truncated

        view["state_columns"] = tuple(label for _key, label in TAX_STATE_COLUMNS)
        view["bank_states"] = tuple({
            "account": accounts.get(entry.tax_account_id, "Konto unbekannt") if entry.tax_account_id else "Konto unbekannt",
            "as_of": f"{entry.as_of:%d.%m.%Y}" if entry.as_of else "unbekannt",
            "cells": tuple(exact_money(dict(entry.values)[key], entry.currency) if key in dict(entry.values) else "unbekannt"
                           for key, _label in TAX_STATE_COLUMNS),
            "document": url_for("open_document", document_id=entry.document_id),
        } for entry in getattr(overview, "bank_states", ()))
        return view

    from portman_v10.web.tax_page import register_tax_page
    render_tax = register_tax_page(
        app, workflow, available=tax_available, all_pages=all_pages, all_accounts=all_accounts, analysis_view=analysis_tax_view,
        year_view=tax_year_view, recalculation_view=lambda year: advance_tax_checks(year), euro=plain_euro, percent_text=percent_text,
        chrome=lambda: {"nav": neu_view.NEU_NAV, "branch": branch, "commit": commit, "profile": profile, "csrf_token": tax_csrf()})

    @app.post("/tax")
    def save_tax_subject():
        if not tax_available():
            return render_tax("einstellungen", error="Steuerbezüge sind im Datenkern noch nicht verfügbar.", status=501)
        subject_id = request.form.get("tax_subject_id", "").strip()
        form = {"tax_subject_id": subject_id, "bank_owner_context": request.form.get("bank_owner_context", ""), "owner_label": request.form.get("owner_label", ""),
                "account_ids": tuple(request.form.getlist("account_ids")), "no_church_tax": request.form.get("no_church_tax") == "1"}

        def retry(message, code):
            return render_tax("einstellungen", error=message, status=code, subject_form=form)
        try:
            saved = workflow.save_tax_subject(tax_subject_input(request.form))
        except TaxFormError as failure:
            return retry(f"Steuerbezug nicht gespeichert: {failure}", 400)
        except ApplicationError as failure:
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Der Steuerbezug wurde inzwischen geändert; bitte neu laden." if stale else failure.message
            return retry(f"Steuerbezug nicht gespeichert: {message}", 409 if stale else 400)
        return redirect(url_for("neu_tax_page", ansicht="einstellungen", manual_ok=f"Steuerbezug „{saved.bank_owner_context}“ gespeichert."), code=303)

    @app.post("/tax/loss-pot-setting")
    def save_tax_institution_setting():
        if not tax_available() or not hasattr(workflow, "save_tax_institution_setting"):
            return render_tax("einstellungen", error="Einstellungen für Verlusttöpfe sind im Datenkern noch nicht verfügbar.", status=501)
        try:
            institution = request.form.get("institution", "").strip()
            enabled = request.form.get("track_loss_pots")
            expected_revision = int(request.form.get("expected_revision", ""))
            if enabled not in {"0", "1"}:
                raise ValueError("Einstellung fehlt")
            saved_setting = workflow.save_tax_institution_setting(
                TaxInstitutionSettingInput(institution, enabled == "1", expected_revision))
        except (ValueError, ApplicationError) as failure:
            stale = isinstance(failure, ApplicationError) and failure.code == ErrorCode.STALE_REVISION
            message = "Die Einstellung wurde inzwischen geändert; bitte neu laden." if stale else str(failure)
            return render_tax("einstellungen", error=f"Einstellung nicht gespeichert: {message}", status=409 if stale else 400)
        return redirect(url_for("neu_tax_page", ansicht="einstellungen", jahr=parse_tax_year(request.form.get("year"), date.today()),
                                manual_ok=f"Verlusttöpfe {saved_setting.institution} gespeichert."), code=303)

    @app.post("/tax/loss-pot-opening")
    def save_loss_pot_opening():
        try:
            year = int(request.form.get("year", ""))
            if not 1900 <= year <= 2100:
                raise ValueError("Steuerjahr ungültig")
        except ValueError:
            abort(400, description="Steuerjahr ungültig")
        target = url_for("neu_tax_page", ansicht="toepfe", jahr=year, subject=request.form.get("subject") or None)
        try:
            expected_data_revision = int(request.form.get("data_revision", ""))
            if current_data_revision(-1) != expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Belege oder Buchungen wurden geändert; bitte neu laden")
            accounts = all_accounts()
            subjects = tuple(all_pages(workflow.list_tax_subjects))
            institutions = {account.institution.strip() for account in accounts if account.institution and account.institution.strip()}
            settings = tuple(workflow.get_tax_institution_setting(institution) for institution in institutions)
            data = loss_offset_view(year, accounts, subjects, settings)
            key = (request.form.get("bank", "").casefold(), request.form.get("scope_id", ""), request.form.get("pot", ""))
            form = data["opening_forms"].get(key) if data else None
            if form is None or form["date"] != request.form.get("opening_date") or form["document_id"] != request.form.get("document_id"):
                raise ApplicationError(ErrorCode.STALE_REVISION, "Erster Beleg oder belegter Anfangsstand wurde geändert; bitte neu laden")
            amount = request.form.get("amount", "").strip().replace(" ", "").replace("\xa0", "")
            if "," in amount:
                amount = amount.replace(".", "").replace(",", ".")
            workflow.save_loss_pot_opening(LossPotOpeningInput(
                key[0], key[1], key[2], year, date.fromisoformat(form["date"]), ExactValue(canonical_decimal(amount)),
                form["document_id"], int(request.form.get("expected_revision", "")), expected_data_revision))
        except (ValueError, ApplicationError) as failure:
            message = failure.message if isinstance(failure, ApplicationError) else str(failure)
            return redirect(f"{target}&{urlencode({'manual_error': message})}", code=303)
        return redirect(f"{target}&{urlencode({'manual_ok': 'Anfangsstand gespeichert.'})}", code=303)

    ADVANCE_CHECK_STATUS = {"match": ("stimmt", "ok"), "rounding": ("Rundung", "warn"),
                            "price": ("Kursunterschied", "warn"), "deviation": ("Abweichung", "danger"),
                            "unknown": ("unbekannt", "warn")}

    LOSS_OFFSET_POTS = (("STOCK_LOSSES", "Verluste Aktien"), ("STOCK_GAINS", "Gewinne Aktien"), ("STOCK_BALANCE", "Saldo Aktien"),
                        ("OTHER_LOSSES", "Verluste allgemein"), ("OTHER_GAINS", "Gewinne allgemein"), ("OTHER_BALANCE", "Saldo allgemein"),
                        ("FOREIGN_TAX", "Quellensteuertopf"), ("CREDITED_FOREIGN_TAX", "angerechnete Quellensteuer"),
                        ("NEGATIVE_FOREIGN_TAX", "negative Quellensteuer"), ("EXEMPTION_REMAINING", "Sparer-Pauschbetrag frei"))
    LOSS_OFFSET_SOURCES = {"LOSS_OFFSET": "Verlustverrechnung", "TAX_ADJUSTMENT": "Steuerausgleich",
                           "TAX_NOTICE_STATE": "Stand laut Mitteilung"}
    LOSS_OFFSET_TAXES = {"CAPITAL_GAINS_TAX": "KapESt", "SOLIDARITY_SURCHARGE": "Soli", "CHURCH_TAX": "KiSt"}

    loss_review_memo: dict = {}

    def loss_offset_view(year: int, accounts, tax_subjects, institution_settings=()) -> dict | None:
        """Parserauftrag 4.55: Topfstände und Verrechnungsläufe je Bank (kumulierte Bankwerte, nie summiert)."""
        lister = getattr(workflow, "list_loss_offsets", None)
        if lister is None:
            return None
        records = lister(year)
        names = {account.account_id: account.name for account in accounts}
        from portman_v10.application.loss_pot_reconciliation import review_foreign_tax_pots, review_loss_pot_history

        get_sales = getattr(workflow, "get_realized_gains", None)
        review = ()
        review_error = None
        # Prüfung je Datenstand merken (20.12.2026): Sie liest alle Bezugsjahre und kostete jeden Aufbau des Reiters
        # Steuern rund eine halbe Sekunde. Stempel wie Rechenstand; Tagesdatum, weil die Prüfung „heute“ verwendet.
        stamp_of = getattr(workflow, "get_result_stamp", None)
        memo_key = ((stamp_of(), year, date.today(), tuple(account.account_id for account in accounts),
                     tuple(subject.tax_subject_id for subject in tax_subjects),
                     tuple((item.institution, item.track_loss_pots) for item in institution_settings))
                    if stamp_of is not None and getattr(workflow, "results", None) is not None else None)
        if memo_key is not None and loss_review_memo.get("key") == memo_key:
            review, review_error, get_sales = loss_review_memo["value"] + (None,)
        if get_sales is not None and accounts:
            try:
                sales = get_sales(year)
                load_activity = getattr(workflow, "list_loss_pot_activity", None)
                first_reference_year = getattr(workflow, "first_loss_pot_reference_year", None)
                first_year = first_reference_year(year) if first_reference_year is not None else year
                instruments = tuple(all_pages(workflow.list_instruments))
                settings = {item.institution.casefold(): item.track_loss_pots for item in institution_settings}
                opening_lister = getattr(workflow, "list_loss_pot_openings", None)
                manual_openings = opening_lister(year) if opening_lister is not None else ()
                review = review_loss_pot_history(year, first_year, tuple(accounts), instruments, tax_subjects,
                                                 sales.items, records, date.today(), lister, load_activity or (lambda year: ()),
                                                 institution_settings=settings, manual_openings=manual_openings)
                annual_lister = getattr(workflow, "list_annual_tax_statements", None)
                if annual_lister is not None:
                    annual_records = []
                    if tax_subjects:
                        for subject in tax_subjects:
                            annual_records.extend(annual_lister(year, subject.tax_subject_id))
                    else:
                        annual_records.extend(annual_lister(year))
                    annual_records = tuple({record.record_id: record for record in annual_records}.values())
                    transaction_overviews = tuple(workflow.get_tax_year_overview(year, subject.tax_subject_id)
                                                  for subject in tax_subjects) if hasattr(workflow, "get_tax_year_overview") else ()
                    review += review_foreign_tax_pots(year, tuple(accounts), tax_subjects, annual_records, records,
                                                      institution_settings=settings, transaction_overviews=transaction_overviews)
            except ApplicationError as error:
                review_error = error.message
            if memo_key is not None:
                loss_review_memo.clear()
                loss_review_memo.update(key=memo_key, value=(review, review_error))

        def amount(value):
            return neu_view.de_number(value.text, min_decimals=2) if value is not None else "unbekannt"

        banks = {}
        for record in records:
            banks.setdefault(record.bank, []).append(record)
        view_banks = []
        for bank, entries in sorted(banks.items()):
            latest = {}
            for entry in entries:  # nach Stichtag sortiert: letzter ausgewiesener Stand je Topf
                for pot in entry.pots:
                    if pot.after is not None:
                        latest[pot.pot] = (pot.after, entry.as_of)
            rows = []
            for entry in entries:
                changes = tuple(f"{label}: {amount(pot.before)} → {amount(pot.after)}"
                                for key, label in LOSS_OFFSET_POTS for pot in entry.pots
                                if pot.pot == key and (pot.before is None or pot.after is None or pot.before.text != pot.after.text))
                taxes = tuple(f"{LOSS_OFFSET_TAXES.get(tax.kind, tax.kind)}{f' P{tax.holder}' if tax.holder else ''}: "
                              f"{amount(tax.before)} → {amount(tax.after)}"
                              + (f" (Erstattung {amount(tax.refund)})" if tax.refund is not None and tax.refund.text != "0" else "")
                              for tax in entry.taxes
                              if tax.refund is not None and tax.refund.text != "0"
                              or (tax.before is not None and tax.after is not None and tax.before.text != tax.after.text))
                rows.append({"as_of": f"{entry.as_of:%d.%m.%Y}", "source": LOSS_OFFSET_SOURCES.get(entry.source, entry.source),
                             "account": names.get(entry.account_id) or names.get(entry.depot_account_id) or entry.account_reference or "–",
                             "refund": exact_money(entry.refund_total, entry.currency) or "–",
                             "changes": changes, "taxes": taxes,
                             "document": url_for("open_document", document_id=entry.document_id) if entry.document_id else None})
            view_banks.append({"bank": {"ing": "ING", "baader": "Baader Bank", "comdirect": "comdirect"}.get(bank, bank),
                               "latest": tuple({"label": label, "value": exact_money(latest[key][0], "EUR"), "as_of": f"{latest[key][1]:%d.%m.%Y}"}
                                               for key, label in LOSS_OFFSET_POTS if key in latest),
                               "rows": tuple(rows), "runs": sum(1 for entry in entries if entry.source != "TAX_NOTICE_STATE")})
        data_revision = current_data_revision(-1)
        opening_forms = {}
        if hasattr(workflow, "save_loss_pot_opening"):
            for row in review:
                if (row.pot not in {"STOCK_LOSSES", "OTHER_LOSSES"} or row.opening_candidate_date is None
                        or row.opening_candidate_document_id is None or row.opening_source not in {"", "manuell"}):
                    continue
                manual = row.manual_opening
                opening_forms[(row.bank.casefold(), row.scope_id, row.pot)] = {
                    "bank": row.bank, "scope_id": row.scope_id, "pot": row.pot,
                    "date": row.opening_candidate_date.isoformat(), "date_text": neu_view.german_date(row.opening_candidate_date),
                    "document_id": row.opening_candidate_document_id, "revision": manual.revision if manual else 0,
                    "amount": manual.amount.text.replace(".", ",") if manual and manual.day == row.opening_candidate_date else "",
                    "data_revision": data_revision,
                }
        return {"banks": tuple(view_banks), "count": len(records), "review": review, "review_error": review_error,
                "opening_forms": opening_forms}

    def advance_tax_checks(year: int) -> dict | None:
        """V10-221: Rückrechnung belegter Vorabpauschalen (Zufluss im Jahr) nur aus dem Kern; reine Formatierung."""
        recalculate = getattr(workflow, "recalculate_advance_tax", None)
        if recalculate is None:
            return None

        def unit(value):
            return neu_view.de_number(value.display(4)) if value is not None else "unbekannt"

        def price(value, day):
            return f"{unit(value)}{f' ({day:%d.%m.%Y})' if day else ''}"

        cache = {}
        accounts = {account.account_id: account.name for account in all_accounts()}
        try:
            result = recalculate(year)
        except ApplicationError as failure:
            return {"rows": (), "error": failure.message}
        return {"error": None, "rows": tuple({
            "instrument": instrument_label(check.instrument_id, cache)[0],
            "instrument_url": url_for("instrument_detail", instrument_id=check.instrument_id) + "#partial-exemption",
            "depot": accounts.get(check.depot_account_id, "Depot offen") if check.depot_account_id else "Depot offen",
            "calendar_year": check.calendar_year, "units": unit(check.units), "weighted_units": unit(check.weighted_units),
            "price_start": price(check.price_start, check.price_start_date), "price_end": price(check.price_end, check.price_end_date),
            "base_rate": percent_text(check.base_rate) if check.base_rate is not None else "unbekannt",
            "advance": plain_euro(check.advance), "stated_advance": exact_money(check.stated_advance, "EUR"),
            "taxable": plain_euro(check.taxable), "stated_taxable": exact_money(check.stated_taxable, "EUR"),
            "difference": plain_euro(check.advance_difference if check.advance_difference is not None else check.taxable_difference, True),
            "implied": unit(check.implied_price_start) if check.implied_price_start is not None else None,
            "status": ADVANCE_CHECK_STATUS[check.status][0], "alert": check.status not in ("match", "rounding", "price"),
            "reasons": check.reasons, "document": url_for("open_document", document_id=check.document_id),
        } for check in result.checks)}

    @app.post("/tax/base-rates")
    def save_base_rate():
        """V10-218: Basiszins je Jahr über save_base_rate; Prozent im Formular, Anteil im Kern (2,53 → 0.0253)."""
        try:
            year = int(request.form.get("tax_year", "").strip())
            text = request.form.get("rate_percent", "").strip().replace(",", ".").rstrip("%").strip()
            rate = ExactValue(canonical_decimal(format(Decimal(text) / 100, "f")))
            published = request.form.get("published_on", "").strip()
            expected = request.form.get("expected_revision", "").strip()
            value = BaseRateInput(year, rate, request.form.get("source", ""), date.fromisoformat(published) if published else None,
                                  int(expected) if expected else None)
        except (ValueError, ArithmeticError) as failure:
            reason = "bitte eine Zahl eingeben, z. B. 2,53." if isinstance(failure, ArithmeticError) else failure
            return render_tax("vorab", error=f"Basiszins nicht gespeichert: {reason}", status=400, base_rate_form=request.form)
        try:
            workflow.save_base_rate(value)
        except ApplicationError as failure:
            message = ("Basiszins nicht gespeichert: Für dieses Jahr gibt es bereits einen Wert oder er wurde inzwischen geändert; "
                       "bitte in der Tabelle ändern." if failure.code == ErrorCode.STALE_REVISION else failure.message)
            return render_tax("vorab", error=message, status=409 if failure.code == ErrorCode.STALE_REVISION else 400, base_rate_form=request.form)
        return redirect(url_for("neu_tax_page", ansicht="vorab", manual_ok=f"Basiszins {year} gespeichert.") + "#base-rates", code=303)

    @app.post("/tax/<tax_subject_id>/order")
    def save_exemption_order(tax_subject_id: str):
        form = {key: request.form.get(key, "") for key in ("tax_year", "valid_from", "valid_to", "amount", "expected_revision")}

        def retry(message, code):
            return render_tax("freistellung", year=parse_tax_year(form["tax_year"], date.today()), subject_id=tax_subject_id,
                              error=f"Freistellungsauftrag nicht gespeichert: {message}", status=code, order_form=form)
        try:
            order = workflow.save_exemption_order(exemption_order_input(request.form, tax_subject_id))
        except TaxFormError as failure:
            return retry(str(failure), 400)
        except ApplicationError as failure:
            if failure.code == ErrorCode.NOT_FOUND:
                abort(404, description=failure.message)
            stale = failure.code == ErrorCode.STALE_REVISION
            message = "Der Auftrag wurde inzwischen geändert; bitte neu laden." if stale else failure.message
            return retry(message, 409 if stale else 400)
        return redirect(url_for("neu_tax_page", ansicht="freistellung", jahr=order.tax_year, manual_ok="Freistellungsauftrag gespeichert."), code=303)

    @app.get("/documents/<document_id>")
    def open_document(document_id: str):
        try:
            document = workflow.get_document(document_id)
        except ApplicationError as error:
            abort(404, description=error.message)
        # V10-183: CSV-Belege als Text anzeigen, nie als ausführbaren Inhalt.
        csv_document = document.metadata.media_type in {"text/csv","application/vnd.portman.online+json"}
        return send_file(
            BytesIO(document.content),
            mimetype="text/plain; charset=utf-8" if csv_document else "application/pdf",
            as_attachment=False,
            download_name=document.metadata.name,
            conditional=False,
        )

    @app.errorhandler(404)
    def not_found(error):
        return render_template("index.html", error=getattr(error, "description", "Seite nicht gefunden."), branch=branch, commit=commit, profile=profile), 404

    @app.errorhandler(403)
    def forbidden(error):
        return render_template("index.html", error=getattr(error, "description", "Anfrage nicht erlaubt."), branch=branch, commit=commit, profile=profile), 403

    from portman_v10.web.market_cache import register_market_cache
    register_market_cache(app, workflow, branch=branch, commit=commit, profile=profile)
    from portman_v10.web.dividends import register_dividends
    register_dividends(app, workflow, branch=branch, commit=commit, profile=profile)
    return app


def main() -> None:
    data_dir = Path(os.environ.get("PORTMAN_V10_WEB_DATA", PACKAGE_ROOT / "data" / "web-test")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    branch = os.environ.get("PORTMAN_V10_BRANCH", _git_value("branch", "--show-current"))
    commit = os.environ.get("PORTMAN_V10_COMMIT", _git_value("rev-parse", "--short", "HEAD"))
    # Kompositionswurzel: OpenFIGI-Client je nach Umgebung aktivieren und dem Anwendungskern übergeben (V10-102).
    figi_lookup = FigiLookup(data_dir / "openfigi", enabled=lookup_enabled())
    # Rechenstand (docs/Hintergrunddienst.md, Stufe 3): passende Ergebnisse überstehen den Neustart; alte Stände zeigt nur
    # der Tray mit laufendem Hintergrund.
    from portman_v10.infrastructure.result_store import FILE_NAME as RESULT_FILE, ResultStore
    workflow = ImportWorkflow(SQLiteStore(data_dir / "v10.sqlite"), data_dir, figi_lookup=figi_lookup,
                              result_store=ResultStore(data_dir / RESULT_FILE))
    app = create_app(workflow, branch=branch, commit=commit, profile=f"isoliertes Web-Testprofil · {data_dir / 'v10.sqlite'}",
                     xray_prefetch=True)
    try:
        app.run(host="127.0.0.1", port=int(os.environ.get("PORTMAN_V10_WEB_PORT", "8765")), debug=False, use_reloader=False, threaded=True)
    finally:
        workflow.close()


if __name__ == "__main__":
    main()
