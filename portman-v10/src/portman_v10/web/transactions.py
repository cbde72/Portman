"""Seite „Alle Buchungen“: Filterformular → Search (Anwendungsvertrag); Suche und Sortierung im Datenkern."""
from dataclasses import dataclass, field

from portman_v10.application.contracts import Search
from portman_v10.web.openings import OpeningFormError, date_from_text, exact_from_text

# Vorgangsarten der Übernahmepfade; unbekannte Werte werden unverändert angezeigt.
KIND_LABELS = {
    "BUY": "Kauf",
    "SELL": "Verkauf",
    "REDEMPTION": "Einlösung",
    "DIVIDEND": "Ertrag/Dividende",
    "CASH_BOOKING": "Kontobuchung",
    "opening_balance": "Eröffnungsbestand",
}
COMPLETENESS_LABELS = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}
COMPLETENESS_TONES = {"complete": "ok", "incomplete": "warn", "unknown": "muted"}
PAGE_SIZE = 100

# V10-72: Abhilfe je vom Kern gelieferten Grund (nur Anzeigetext, keine Bewertung). Schlüssel = Textanfang aus parser_adapter.
COMPLETENESS_HINTS = (
    ("bestandswirksame Geld- oder Mengenposition",
     "Der Beleg enthält keine buchbare Geld- oder Stückbewegung. Abrechnung bzw. Kontoauszug mit der Bewegung als Zweitbeleg importieren."),
    ("eindeutige V10-Kontozuordnung",
     "Konto bzw. Depot mit der Kennung aus dem Beleg (IBAN, Depotnummer) unter „Konten & Depots“ anlegen oder ergänzen, "
     "dann den Import zurücknehmen und erneut einreichen."),
    ("eindeutige V10-Zuordnung für jede Geld-/Mengenposition",
     "Fehlendes Konto bzw. Depot mit der Belegkennung anlegen oder ergänzen, dann den Import zurücknehmen und erneut einreichen."),
    ("Keine eindeutige V10-Instrumentzuordnung",
     "Wertpapier unter „Instrumente“ mit ISIN bzw. WKN aus dem Beleg anlegen, dann den Import zurücknehmen und erneut einreichen."),
    ("Geldbewegung ist nur erwartet",
     "Die Geldbewegung ist nur angekündigt. Kontoauszug oder Finanzreport mit der tatsächlichen Buchung importieren und zuordnen."),
    ("Storno-/Korrekturbezug",
     "Stornos werden noch nicht unterstützt. Buchung fachlich prüfen; bei Bedarf den Import zurücknehmen."),
    ("Bankreferenz fehlt",
     "Nur Hinweis: Der Beleg enthält keine Bankreferenz; Dubletten werden über Konto, Betrag und Datum geprüft. Keine Aktion nötig."),
)
DEFAULT_COMPLETENESS_HINT = ("Angabe fehlt im Beleg. Einen Beleg mit dieser Angabe als Zweitbeleg importieren "
                             "oder den Import zurücknehmen und nach Korrektur erneut einreichen.")


def completeness_hint(reason: str) -> str:
    return next((hint for prefix, hint in COMPLETENESS_HINTS if reason.startswith(prefix)), DEFAULT_COMPLETENESS_HINT)


def completeness_details(summary) -> dict:
    """Gründe und Abhilfe aus TransactionSummary.completeness_reasons/notices (V10-72); ohne Kernfeld kein Raten."""
    reasons = getattr(summary, "completeness_reasons", None)
    notices = tuple(getattr(summary, "notices", None) or ())
    lines = tuple({"reason": reason, "hint": completeness_hint(reason)} for reason in (reasons or ()))
    notice_lines = tuple({"reason": notice, "hint": completeness_hint(notice)} for notice in notices)
    if summary.completeness == "complete" and not notice_lines:
        title = "Vollständig: alle für die Buchung nötigen Angaben sind belegt."
    elif summary.completeness == "complete":
        title = "Vollständig. Hinweise:"
    elif reasons is None:
        title = ("Unvollständig: Die Gründe liefert der Datenkern noch nicht (V10-72)." if summary.completeness == "incomplete"
                 else "Unbekannt: Vollständigkeit ist nicht belegt.")
    elif not lines:
        title = "Unvollständig: kein Grund gespeichert."
    else:
        title = "Unvollständig:"
    text = "\n".join([title, *(f"• {line['reason']} → {line['hint']}" for line in lines + notice_lines)])
    return {"reasons": lines, "notices": notice_lines, "title": text, "known": reasons is not None}
# Längere Texte sind ganze Belege (z. B. Finanzreport mit Anschreiben), keine Buchungszeile.
DOCUMENT_TEXT_THRESHOLD = 400
DESCRIPTION_MAX = 160


def short_description(text: str | None, kind: str) -> tuple[str, bool]:
    """Kurzbeschreibung für Listen und Detailkopf; (Text, ob der gespeicherte Text ein ganzer Beleg ist).

    Ein ganzer Belegtext wird nicht als Beschreibung gezeigt und nichts wird erraten; der Originaltext
    bleibt im Buchungsdetail zugeklappt erreichbar.
    """
    value = (text or "").strip()
    label = KIND_LABELS.get(kind, kind)
    if not value or value == kind:
        return label, False
    if len(value) > DOCUMENT_TEXT_THRESHOLD:
        return f"{label} – Buchungstext nicht einzeln erfasst", True
    line = " · ".join(part.strip() for part in value.splitlines() if part.strip())
    return (line if len(line) <= DESCRIPTION_MAX else line[:DESCRIPTION_MAX - 1].rstrip() + "…"), False


@dataclass(frozen=True, slots=True)
class TransactionFilter:
    """Eingegebene Filterwerte als Text, damit das Formular sie unverändert wieder anzeigt."""
    text: str = ""
    account_ids: tuple[str, ...] = ()
    instrument_id: str = ""
    kind: str = ""
    completeness: str = ""
    counterparty: str = ""
    purpose: str = ""
    category_id: str = ""
    date_from: str = ""
    date_to: str = ""
    currency: str = ""
    minimum: str = ""
    maximum: str = ""
    active_only: bool = False
    query_args: dict = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return any((self.text, self.account_ids, self.instrument_id, self.kind, self.completeness, self.counterparty, self.purpose, self.category_id, self.date_from,
                    self.date_to, self.currency, self.minimum, self.maximum, self.active_only))


def filter_from_args(args) -> TransactionFilter:
    values = {
        "text": args.get("q", "").strip(),
        "account_ids": tuple(dict.fromkeys(value for value in args.getlist("account") if value.strip())),
        "instrument_id": args.get("instrument", "").strip(),
        "kind": args.get("kind", "").strip(),
        "completeness": args.get("status", "").strip(),
        "counterparty": args.get("counterparty", "").strip(),
        "purpose": args.get("purpose", "").strip(),
        "category_id": args.get("category", "").strip(),
        "date_from": args.get("from", "").strip(),
        "date_to": args.get("to", "").strip(),
        "currency": args.get("currency", "").strip().upper(),
        "minimum": args.get("min", "").strip(),
        "maximum": args.get("max", "").strip(),
        "active_only": args.get("active_only") == "1",
    }
    # Dieselben Parameter für „Weitere Buchungen“ (Cursor kommt hinzu).
    query_args = {key: value for key, value in (
        ("q", values["text"]), ("account", list(values["account_ids"])), ("instrument", values["instrument_id"]),
        ("kind", values["kind"]), ("status", values["completeness"]), ("counterparty", values["counterparty"]),
        ("purpose", values["purpose"]), ("category", values["category_id"]), ("from", values["date_from"]), ("to", values["date_to"]),
        ("currency", values["currency"]), ("min", values["minimum"]), ("max", values["maximum"]),
        ("active_only", "1" if values["active_only"] else ""),
    ) if value}
    return TransactionFilter(**values, query_args=query_args)


def search_from_filter(value: TransactionFilter, cursor: str | None) -> Search:
    """Übersetzung in den Suchvertrag; ungültige Eingaben als OpeningFormError bzw. ValueError mit Klartext."""
    if value.completeness and value.completeness not in COMPLETENESS_LABELS:
        raise OpeningFormError("Status: bitte aus der Liste wählen.")
    if value.currency and (len(value.currency) != 3 or not value.currency.isalpha()):
        raise OpeningFormError("Währung: dreistelliger Code, z. B. EUR.")
    return Search(
        text=value.text,
        account_ids=value.account_ids,
        instrument_ids=(value.instrument_id,) if value.instrument_id else (),
        kinds=(value.kind,) if value.kind else (),
        completeness=value.completeness or None,
        # V10-52: nur belegte Gegenpartei/Verwendungszweck werden durchsucht; der Kern filtert datenbankseitig.
        **({"counterparty": value.counterparty} if value.counterparty else {}),
        **({"purpose": value.purpose} if value.purpose else {}),
        **({"category_id": value.category_id} if value.category_id else {}),
        date_from=date_from_text(value.date_from, "Von", required=False),
        date_to=date_from_text(value.date_to, "Bis", required=False),
        currency=value.currency or None,
        minimum=exact_from_text(value.minimum, "Betrag ab", required=False),
        maximum=exact_from_text(value.maximum, "Betrag bis", required=False),
        include_inactive_accounts=not value.active_only,
        cursor=cursor,
        limit=PAGE_SIZE,
    )
