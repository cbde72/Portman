"""Haushaltsbuch (V10-397): Auswertung vorhandener Geldbuchungen nach Monat, Kategorie und Jahr. Reine Rechnung ohne Speicherzugriff.

Umbuchungen zwischen eigenen Konten zählen nie als Einnahme oder Ausgabe. Eine Kreditkartenabrechnung ist eine Umbuchung,
sobald die Umsätze der Karte für diesen Zeitraum vorliegen; vorher steht sie als Ausgabe unter „Kreditkarte“."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from statistics import median

ZERO = Decimal(0)
KINDS = ("expense", "income", "neutral")
OPEN, TRANSFER, CARD = "offen", "umbuchung", "kreditkarte"      # Schlüssel ohne gespeicherte Kategorie
SPECIAL_NAMES = {OPEN: "Nicht zugeordnet", TRANSFER: "Umbuchungen eigene Konten", CARD: "Kreditkarte (Abrechnung)"}
SPARING, SALARY = "Sparen & Umbuchungen", "Gehalt & Lohn"
DEFAULT_CATEGORIES = (
    (SALARY, "income"), ("Kindergeld & Renten", "income"), ("Sonstige Einnahmen", "income"),
    ("Wohnen & Nebenkosten", "expense"), ("Strom, Gas & Heizung", "expense"), ("Lebensmittel", "expense"), ("Drogerie & Gesundheit", "expense"),
    ("Auto & Tanken", "expense"), ("Bahn, Bus & Parken", "expense"), ("Versicherungen", "expense"), ("Internet, Telefon & Abos", "expense"),
    ("Einkaufen & Kleidung", "expense"), ("Restaurant & Café", "expense"), ("Freizeit & Urlaub", "expense"), ("Lotto & Spiele", "expense"),
    ("Haustiere", "expense"), ("Steuern & Gebühren", "expense"), ("Bargeld", "expense"), ("Spenden & Geschenke", "expense"), (SPARING, "neutral"))
# Allgemein bekannte Händler und Buchungstexte; nur Vorschläge, zugeordnet wird erst nach Bestätigung.
KEYWORDS = (
    (SPARING, ("kleingeld plus - sparen", "extra-konto", "tagesgeld", "festgeld", "wertpapiersparplan")),
    (SALARY, ("lohn - gehalt", "gehalt", "lohn/gehalt", "bezüge", "arbeitslohn")),
    ("Kindergeld & Renten", ("familienkasse", "kindergeld", "rentenversicherung", "rentenservice")),
    ("Lebensmittel", ("edeka", "rewe", "aldi", "lidl", "netto marken", "penny", "kaufland", "norma", "hofladen", "bäckerei", "baeckerei", "metzgerei", "real sb", "globus", "trinkgut", "carrefour", "delhaize", "colruyt", "boulangerie")),
    ("Drogerie & Gesundheit", ("rossmann", "dm drogerie", "dm-drogerie", "dm fil", "müller drogerie", "apotheke", "zahnarzt", "arztpraxis", "krankenhaus")),
    ("Auto & Tanken", ("aral ag", "aral station", "shell", "esso", "tank e.", "tankstelle", "jet tankst", "totalenergies", "star tankst", "kfz-steuer", "adac", "autohaus", "tuev", "dekra")),
    ("Bahn, Bus & Parken", ("deutsche bahn", "db vertrieb", "db fernverkehr", "deutschlandticket", "easypark", "parkhaus", "sanef")),
    ("Versicherungen", ("versicherung", "allianz", "huk-coburg", "huk24", "cosmosdirekt", "rechtsschutz", "ergo ", "devk", "axa ")),
    ("Internet, Telefon & Abos", ("spotify", "netflix", "telekom", "vodafone", "telefonica", "1+1 telecom", "1&1", "1u1", "disney", "audible", "youtube", "anthropic", "openai", "rundfunk", "apple.com/bill", "microsoft")),
    ("Strom, Gas & Heizung", ("stadtwerke", "vattenfall", "e.on", "energie gmbh", "eprimo", "enbw", "lichtblick", "gasversorgung")),
    ("Wohnen & Nebenkosten", ("wasserwerk", "abwasser", "müllabfuhr", "abfallwirtschaft", "grundsteuer", "hausverwaltung", "warmmiete", "kaltmiete", "schornsteinfeger")),
    ("Einkaufen & Kleidung", ("amazon", "zalando", "ebay", "otto gmbh", "ikea", "obi ", "bauhaus", "hornbach", "toom", "media markt", "mediamarkt", "saturn", "h&m", "c&a", "decathlon", "action ")),
    ("Restaurant & Café", ("restaurant", "gasthaus", "gaststätte", "mcdonald", "burger king", "lieferando", "starbucks", "pizzeria", "eiscafe")),
    ("Freizeit & Urlaub", ("airbnb", "booking.com", "hotel", "eventim", "kino", "ryanair", "eurowings", "tui ")),
    ("Lotto & Spiele", ("lotto24", "lotto", "eurojackpot", "tipp24")),
    ("Haustiere", ("futterhaus", "fressnapf", "tierarzt", "tierärzt", "tieraerzt", "zooplus", "kleintier")),
    ("Steuern & Gebühren", ("finanzamt", "bundeskasse", "stadtkasse", "gemeindekasse", "kontoführung", "entgelt girocard", "kontoführungse ntgelt")),
    ("Bargeld", ("bargeldauszahlung", "geldautomat", "bargeldein", "barauszahlung")),
    ("Spenden & Geschenke", ("spende", "unicef", "ärzte ohne grenzen", "deutsches rotes kreuz")))
# Abrechnung einer Karte im Text des Girokontos, ohne Leerzeichen verglichen (Banken trennen mitten im Wort).
CARD_MARKS = {"Miles & More": ("lufthansacreditcard", "lufthansamiles", "miles&more", "milesandmore")}
# Regeln vergleichen den längsten Suchtext zuerst. „Kleingeld Plus - Sparen“ nennt den Händler mit und muss länger bleiben.
PATTERN_LENGTH = 22


@dataclass(frozen=True, slots=True)
class HouseholdSettings:
    accounts: tuple[str, ...] | None = None        # None: noch nicht gewählt, Vorschlag gilt
    start: date = date(2026, 1, 1)                 # ab hier werden offene Zuordnungen gezeigt
    kinds: dict = field(default_factory=dict)      # Kategorie → expense/income/neutral, ohne Angabe Ausgabe
    budgets: dict = field(default_factory=dict)    # Kategorie → Betrag je Monat

    def problem(self) -> str | None:
        if self.accounts is not None and not self.accounts:
            return "Bitte mindestens ein Konto auswählen."
        if any(kind not in KINDS for kind in self.kinds.values()):
            return "Unbekannte Art einer Kategorie."
        if any(not value.is_finite() or value <= 0 or value > 1_000_000 for value in self.budgets.values()):
            return "Ein Budget muss über 0 und höchstens bei 1.000.000 € liegen."
        return None


@dataclass(frozen=True, slots=True)
class HouseholdEntry:
    event_id: str
    day: date
    account_id: str
    amount: Decimal
    payee: str
    pattern: str
    text: str
    category: str                                  # Kategorie-ID oder OPEN/TRANSFER/CARD


@dataclass(frozen=True, slots=True)
class CardStatus:
    account_id: str
    name: str
    payments: int                                  # Abbuchungen vom Girokonto, die zu dieser Karte gehören
    covered: int                                   # davon mit vorhandenen Kartenumsätzen, also Umbuchung
    last_payment: date | None
    entries: int
    selected: bool


@dataclass(frozen=True, slots=True)
class HouseholdBook:
    entries: tuple[HouseholdEntry, ...]
    categories: dict                               # ID → Name
    settings: HouseholdSettings
    accounts: tuple[str, ...]                      # tatsächlich ausgewertete Konten
    data_revision: int
    foreign: int = 0                               # Buchungen in anderer Währung, nicht enthalten
    cards: tuple[CardStatus, ...] = ()

    def name(self, key: str) -> str:
        return SPECIAL_NAMES.get(key) or self.categories.get(key, "Gelöschte Kategorie")

    def kind(self, key: str, amount: Decimal = ZERO) -> str:
        if key == TRANSFER:
            return "neutral"
        if key == OPEN:
            return "income" if amount > 0 else "expense"
        return self.settings.kinds.get(key, "expense")


# Empfänger aus dem Buchungstext ------------------------------------------------------------------------------------
_DAY = r"\d{2}\.\d{2}\.\d{4}"
_AMOUNT = r"[-+]?\d{1,3}(?:\.?\d{3})*,\d{2}"
_KIND = (r"(?:Lastschrift\s*/\s*Belastung|Übertrag\s*/\s*Überweisung|Kartenverfügung?\s*g?|Dauerauftrag\s*/\s*Terminueberw\.?|Dauerauftrag|"
         r"Echtzeitüberweisung|Lastschrift|Gutschrift|Ueberweisung|Überweisung|Gehalt/Rente|Entgelt|Bezüge|Retoure)")
_LEAD = re.compile(rf"^(?:{_DAY}\s+|{_AMOUNT}\s+)+")
_KIND_LEAD = re.compile(rf"^{_KIND}(?:\s+VISA)?\s+", re.IGNORECASE)
_REFERENCE = re.compile(r"^(?=[0-9A-Z]*\d)[0-9A-Z]{8,}\s+[0-9A-Z]{2,}/\d+\s+")
_PAYPAL = re.compile(r"PP\.\d+\.PP\s*/\.?\s*(.+?)(?:,|\s+Ihr\s*E|$)", re.IGNORECASE)
_END = re.compile(rf"\s+{_AMOUNT}(?:\s|$)|//|\s+,|\s+[A-Z]{{2}}\d{{10,}}|\s+End-to-End|\s+(?:NR|Karte Nr\.?)\s+[X\d]|\s+{_DAY}|\s+\d{{4}}-\d{{2}}-\d{{2}}|\s+[A-Z]?\d{{8,}}|\s+Zeitraum:|\s+Mandat:")


@lru_cache(maxsize=50_000)      # V10-436: rund 12.000 Buchungen; nach einer Datenänderung nur neue Texte zerlegen
def payee_of(text: str, counterparty: str | None = None) -> str:
    """Kurzer Name des Empfängers oder Auftraggebers; bleibt ein zusammenhängendes Stück des Buchungstexts."""
    raw = " ".join((text or "").split())
    found = _PAYPAL.search(raw)
    if found:
        return found.group(1).strip()[:40]
    value = re.sub(r"^[A-Z]{2}\d{15,30}(?=\S)", "", " ".join((counterparty or "").split())) if counterparty else raw
    value = _LEAD.sub("", value)
    if value.startswith(("Kontoführung", "Kontofuehrung")):
        return "Entgelt girocard" if "Entgelt girocard" in value else "Kontoführung"
    value = _KIND_LEAD.sub("", value)
    value = re.sub(r"^VISA\s+", "", _REFERENCE.sub("", value))
    value = _END.split(" " + value, maxsplit=1)[0].strip()
    value = re.sub(r"^(?:[A-Z]{2,4}\*|\d{3,}\s+)", "", value)
    value = re.sub(r"(?:\s+\S*\d{3,}\S*)+$", "", value).strip(" ,.-/")
    # Kassenzettel nennen den Händler oft doppelt: „EDEKA MÜLLER 1234 EDEKA MÜLLER“.
    repeated = re.match(r"^(\S+(?:\s\S+)*?)\s(?:\d{3,}\s)?\1", value, re.IGNORECASE)
    if repeated and len(repeated.group(1)) >= 4:
        value = repeated.group(1)
    return value[:40].strip() or (raw[:40].strip() or "Ohne Text")


def pattern_of(payee: str, searchable: str) -> str:
    """Suchtext für eine Regel: muss wörtlich im Text stehen, den der Speicher durchsucht."""
    value = payee[:PATTERN_LENGTH].strip()
    if value.casefold() in searchable.casefold():
        return value
    generic = ("lastschrift", "gutschrift", "überweisung", "ueberweisung", "kartenzahlung", "belastung")     # träfe fast alles
    words = sorted((word for word in value.split() if len(word) >= 4 and word.casefold() not in generic and word.casefold() in searchable.casefold()), key=len, reverse=True)
    return words[0] if words else ""


def _keyword_match(text: str) -> tuple[str, str] | None:
    value = text.casefold()
    for name, words in KEYWORDS:
        for word in words:
            position = value.find(word)
            if position >= 0 and (position == 0 or not value[position - 1].isalpha()):
                return name, word.strip()
    return None


def compact_text(text: str) -> str:
    """Buchungstext ohne Leerraum und Groß-/Kleinschreibung für die Kartensuche."""
    return "".join(text.split()).casefold()


def is_card_payment(compact: str, institution: str, numbers: tuple[str, ...] = ()) -> bool:
    """compact: Text aus compact_text; numbers: vollständige Kartennummern, die ausgebende Bank nennt im Einzug oft nur sie."""
    return any(mark in compact for mark in (*CARD_MARKS.get(institution, ()), *numbers))


# Monate ------------------------------------------------------------------------------------------------------------
def month_start(day: date) -> date:
    return day.replace(day=1)


def add_months(day: date, count: int) -> date:
    index = day.year * 12 + day.month - 1 + count
    year, month = divmod(index, 12)
    last = (date(year + (month == 11), (month + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month + 1, min(day.day, last))


@dataclass(frozen=True, slots=True)
class Totals:
    income: Decimal = ZERO
    expense: Decimal = ZERO                        # positiv; Erstattungen mindern

    @property
    def surplus(self) -> Decimal:
        return self.income - self.expense

    @property
    def rate(self) -> Decimal | None:
        """Sparquote in Prozent; ohne Einnahmen oder bei einem Minus keine Aussage."""
        return self.surplus * 100 / self.income if self.income > 0 and self.surplus >= 0 else None


@dataclass(frozen=True, slots=True)
class CategoryRow:
    key: str
    name: str
    kind: str
    amount: Decimal                                # im Sinn der Art positiv
    count: int
    share: Decimal | None                          # Anteil an Einnahmen oder Ausgaben in Prozent
    average: Decimal | None                        # Mittel der vorherigen vollen Monate, höchstens 12


@dataclass(frozen=True, slots=True)
class MonthView:
    start: date
    totals: Totals
    rows: tuple[CategoryRow, ...]
    trend: tuple[tuple[date, Totals], ...]         # zwölf Monate bis zu diesem


def _groups(book: HouseholdBook, entries) -> dict[tuple[str, str], list[HouseholdEntry]]:
    groups = defaultdict(list)
    for entry in entries:
        groups[entry.category, book.kind(entry.category, entry.amount)].append(entry)
    return groups


def _signed(kind: str, amount: Decimal) -> Decimal:
    return ZERO - amount if kind == "expense" else amount


def totals_of(book: HouseholdBook, entries) -> Totals:
    income = expense = ZERO
    for entry in entries:
        kind = book.kind(entry.category, entry.amount)
        if kind == "income":
            income += entry.amount
        elif kind == "expense":
            expense -= entry.amount
    return Totals(income, expense)


def _by_month(book: HouseholdBook) -> dict[date, list[HouseholdEntry]]:
    months = defaultdict(list)
    for entry in book.entries:
        months[month_start(entry.day)].append(entry)
    return months


def month_view(book: HouseholdBook, start: date) -> MonthView:
    months = _by_month(book)
    entries = months.get(start, ())
    totals = totals_of(book, entries)
    first = min(months, default=start)
    before = [month for month in (add_months(start, -back) for back in range(1, 13)) if month >= first]
    past = {key: sum((_signed(key[1], item.amount) for item in items), ZERO)
            for key, items in _groups(book, [entry for month in before for entry in months.get(month, ())]).items()}
    groups = _groups(book, entries)
    rows = []
    # Auch Kategorien mit Budget ohne Buchung zeigen.
    for key, kind in {*groups, *((key, "expense") for key in book.settings.budgets if key in book.categories and book.kind(key) == "expense")}:
        items = groups.get((key, kind), ())
        amount = sum((_signed(kind, item.amount) for item in items), ZERO)
        base = {"income": totals.income, "expense": totals.expense}.get(kind, ZERO)
        rows.append(CategoryRow(key, book.name(key), kind, amount, len(items), amount * 100 / base if base > 0 else None,
                                past.get((key, kind), ZERO) / len(before) if before else None))
    rows.sort(key=lambda row: (KINDS.index(row.kind), -row.amount, row.name))
    trend = tuple((month, totals_of(book, months.get(month, ()))) for month in (add_months(start, back) for back in range(-11, 1)))
    return MonthView(start, totals, tuple(rows), trend)


# Budgets -----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class BudgetRow:
    key: str
    name: str
    budget: Decimal | None
    spent: Decimal
    average: Decimal | None
    used: Decimal | None                           # Prozent des Budgets
    left: Decimal | None
    state: str                                     # ok, knapp, ueber oder leer


def budget_rows(book: HouseholdBook, view: MonthView) -> tuple[BudgetRow, ...]:
    """Ampel: ab 80 % knapp, über 100 % überschritten."""
    found = {row.key: row for row in view.rows if row.kind == "expense"}
    result = []
    for key in {*(item for item in book.categories if book.kind(item) == "expense"), *(key for key in found if key != OPEN)}:
        row, budget = found.get(key), book.settings.budgets.get(key)
        spent = row.amount if row else ZERO
        used = spent * 100 / budget if budget else None
        result.append(BudgetRow(key, book.name(key), budget, spent, row.average if row else None, used, budget - spent if budget else None,
                                "" if used is None else "ueber" if used > 100 else "knapp" if used >= 80 else "ok"))
    return tuple(sorted(result, key=lambda row: (row.budget is None, -(row.used or ZERO), -row.spent, row.name)))


# Zuordnen ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class OpenGroup:
    payee: str
    pattern: str
    count: int
    total: Decimal                                 # Saldo
    moved: Decimal                                 # Summe ohne Vorzeichen, bestimmt die Reihenfolge
    last: date
    sample: str
    event_id: str
    suggestion: str | None                         # Name einer üblichen Kategorie


def open_groups(book: HouseholdBook) -> tuple[OpenGroup, ...]:
    """Nicht zugeordnete Buchungen ab dem Startdatum, nach Empfänger zusammengefasst; größte Bewegung zuerst."""
    groups: dict[tuple[str, str], list[HouseholdEntry]] = defaultdict(list)
    suggestions: dict[tuple[str, str], str] = {}
    for entry in book.entries:
        if entry.category != OPEN or entry.day < book.settings.start:
            continue
        match = _keyword_match(entry.payee) or _keyword_match(entry.text)
        if match and match[1] not in entry.text.casefold():
            match = None                           # Zeilenumbruch mitten im Stichwort: Regel fände die Buchung nicht
        # Längere Stichwörter fassen Filialen zusammen; kurze stecken zu leicht in anderen Texten.
        key = ("stichwort", match[1]) if match and len(match[1]) >= 5 else ("name", entry.payee.casefold())
        groups[key].append(entry)
        if match:
            suggestions[key] = match[0]
    result = []
    for key, items in groups.items():
        latest = max(items, key=lambda item: (item.day, item.event_id))
        names = {item.payee.casefold() for item in items}
        payee = latest.payee if len(names) == 1 else key[1][:1].upper() + key[1][1:]
        result.append(OpenGroup(payee, key[1] if key[0] == "stichwort" else latest.pattern, len(items), sum((item.amount for item in items), ZERO),
                                sum((abs(item.amount) for item in items), ZERO), latest.day,
                                " ".join(latest.text.split())[:160], latest.event_id, suggestions.get(key)))
    return tuple(sorted(result, key=lambda item: (-item.moved, item.payee)))


# Fixkosten ---------------------------------------------------------------------------------------------------------
RHYTHMS = ((1, 26, 35, "monatlich"), (2, 55, 67, "alle 2 Monate"), (3, 82, 100, "vierteljährlich"), (6, 170, 195, "halbjährlich"), (12, 350, 380, "jährlich"))


@dataclass(frozen=True, slots=True)
class FixedCost:
    payee: str
    category: str
    rhythm: str
    months: int
    amount: Decimal                                # letzter Betrag, positiv
    previous: Decimal | None                       # abweichender Betrag davor
    last: date
    expected: date
    late: bool
    monthly: Decimal
    count: int


def _rhythm(items):
    """Rhythmus der letzten bis zu zwölf Zahlungen oder None; Beträge müssen ähnlich bleiben."""
    days = sorted({item.day for item in items})[-12:]
    if len(days) < 3:
        return None
    gaps = [(right - left).days for left, right in zip(days, days[1:])]
    middle = median(gaps)
    for months, low, high, label in RHYTHMS:
        if low <= middle <= high and sum(low - 4 <= gap <= high + 4 for gap in gaps) * 4 >= len(gaps) * 3:
            amounts = [abs(item.amount) for item in items if item.day >= days[0]]
            center = median(amounts)
            if len(amounts) <= len(days) + 1 and sum(abs(value - center) * 10 <= center * 3 for value in amounts) * 4 >= len(amounts) * 3:
                return months, label
    return None


def fixed_costs(book: HouseholdBook, as_of: date) -> tuple[FixedCost, ...]:
    """Regelmäßige Abbuchungen; ausgelaufene (mehr als ein halber Rhythmus überfällig) entfallen."""
    groups = defaultdict(list)
    for entry in book.entries:
        if entry.amount < 0 and entry.day <= as_of and book.kind(entry.category, entry.amount) == "expense":
            groups[entry.payee.casefold()].append(entry)
    result = []
    for items in groups.values():
        found = _rhythm(items)
        parts = [(items, found)] if found else []
        if not found:                              # mehrere Verträge beim selben Empfänger: nach Betrag trennen
            by_amount = defaultdict(list)
            for item in items:
                by_amount[item.amount].append(item)
            parts = [(part, rhythm) for part in by_amount.values() if (rhythm := _rhythm(part))]
        for part, (months, label) in parts:
            ordered = sorted(part, key=lambda item: (item.day, item.event_id))
            last = ordered[-1]
            expected = add_months(last.day, months)
            if as_of > expected + timedelta(days=months * 15):
                continue
            amount, before = abs(last.amount), abs(ordered[-2].amount)
            result.append(FixedCost(last.payee, last.category, label, months, amount, before if before != amount else None, last.day, expected,
                                    as_of > expected + timedelta(days=7), amount / months, len(part)))
    return tuple(sorted(result, key=lambda item: (item.expected, item.payee)))


# Jahre -------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class YearView:
    years: tuple[int, ...]
    totals: dict                                   # Jahr → Totals
    rows: tuple[tuple[str, str, str, dict], ...]   # Schlüssel, Name, Art, Jahr → Betrag
    open_share: dict                               # Jahr → Anteil der Ausgaben ohne Kategorie in Prozent


def year_view(book: HouseholdBook, limit: int = 5) -> YearView:
    years = tuple(sorted({entry.day.year for entry in book.entries}, reverse=True)[:limit])
    per_year = {year: [entry for entry in book.entries if entry.day.year == year] for year in years}
    totals = {year: totals_of(book, items) for year, items in per_year.items()}
    values: dict[tuple[str, str], dict] = defaultdict(dict)
    for year, items in per_year.items():
        for key, group in _groups(book, items).items():
            values[key][year] = sum((_signed(key[1], item.amount) for item in group), ZERO)
    rows = sorted(((key, book.name(key), kind, amounts) for (key, kind), amounts in values.items()),
                  key=lambda row: (KINDS.index(row[2]), -max(row[3].values()), row[1]))
    share = {year: values.get((OPEN, "expense"), {}).get(year, ZERO) * 100 / totals[year].expense if totals[year].expense > 0 else None for year in years}
    return YearView(years, totals, tuple(rows), share)


def average_surplus(book: HouseholdBook, today: date) -> tuple[Decimal, int] | None:
    """Mittlerer Überschuss der letzten vollen Monate (höchstens zwölf) und deren Anzahl."""
    months = _by_month(book)
    if not months:
        return None
    first = min(months)
    used = [month for month in (add_months(month_start(today), -back) for back in range(1, 13)) if month >= first]
    if not used:
        return None
    return sum((totals_of(book, months.get(month, ())).surplus for month in used), ZERO) / len(used), len(used)
