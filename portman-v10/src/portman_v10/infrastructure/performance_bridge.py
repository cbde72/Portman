"""V10-192: Berechnungsbrücke Anfangswert → Endwert (Vorlage Portfolio Performance) aus dem SQLite-Bestand.

Sammelt belegte Fakten (Bestände, Kurse, Vorgänge, Komponenten, Zuordnungen) und wendet die Regeln aus
``portman_v10.domain.performance`` an. Keine Floats; unbekannte Werte bleiben unbekannt und werden ausgewiesen.
"""
from __future__ import annotations

import json

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from datetime import date, timedelta
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from threading import Lock
from weakref import WeakKeyDictionary

from portman_v10.application.contracts import (
    ApplicationError,
    CapitalMonth,
    ErrorCode,
    FundCostLine,
    FundCosts,
    PerformanceBridge,
    PerformanceBridgeCategory,
    PerformanceBridgeNote,
    PerformanceBridgePosition,
    PerformanceValuationLine,
    PeriodReturn,
    PortfolioReturns,
)
from portman_v10.application.instrument_returns import InstrumentEvent, InstrumentMonth, InstrumentReturns, instrument_returns
from portman_v10.infrastructure.cash_movement_types import cash_types_by_event
from portman_v10.infrastructure.manual_amounts import unique_printed_settlement
from portman_v10.domain.performance import (EventFacts, PeriodFifo, ZERO, classify_event, income_tax_documented, income_type,
                                            total_capital_gain)
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.split_prices import SplitPriceAdjuster
from portman_v10.domain.values import ExactValue

_SALE_HANDLERS = ("einloesung", "einloesung_steuer", "wertpapierverkauf", "verkauf_investmentfonds_steuer")
_NET_REPORT_PLUGIN = "user.deka-quartalsbericht"  # Prüfbefund 2: Bericht nennt nur den wiederangelegten Nettobetrag
_PRICE_RANK = {"live": -1, "market": 0, "report": 1, "report_value": 2, "trade": 3}
_CHUNK = 500
_SAMPLE = 20

_NOTE_TEXT = {
    "unclassified": "Kontobuchungen ohne Einordnung als performanceneutral gezählt",
    "untyped_security_credit": "Gutschriften mit Wertpapierbezug ohne belegte Buchungsart (z. B. Kupon) als performanceneutral gezählt",
    "price_forward_filled": "Bewertung mit fortgeschriebenem Kurs (Kursdatum vor dem Stichtag)",
    "value_unknown": "Position ohne Bestand oder Kurs am Stichtag – Wert unbekannt",
    "price_conflict": "Abweichende Kurse gleichen Datums – Wert unbekannt",
    "fx_rate_missing": "Kein Wechselkurs in die Berichtswährung – Wert unbekannt",
    "fx_rate_stale": "Bewertung mit einem Wechselkurs, der älter als sieben Tage ist („Kurse abrufen“ holt fehlende Kurse)",
    "report_difference": "Depotbericht weicht von den Buchungen ab: Unterschied als performanceneutrale Ein- oder Auslieferung gezählt",
    "realized_split_unknown": "Realisierter Kurserfolg nicht aufteilbar (Stückzahl oder Basis fehlt); ganz als unrealisiert gezählt",
    "purchase_without_quantity": "Wertpapierkäufe aus Kontobuchungen ohne Stückzahl (Bestand nur laut Report)",
    "capital_action": "Kapitalmaßnahme im Zeitraum; realisierter Kurserfolg der betroffenen Wertpapiere nur ohne Verkauf belegt",
    "amount_unknown": "Vorgang mit unbekanntem Betrag, Gebühr oder Steuer",
    "component_mismatch": "Gebühren-/Steuerkomponenten passen nicht zur Geldbewegung; Geldbewegung maßgeblich",
    "ambiguous_instrument": "Vorgang mehreren Wertpapieren zugeordnet – Wertpapieranteil unbekannt",
    "cash_incomplete": "Kontostand am Stichtag unvollständig",
    "cash_unknown": "Kontostand am Stichtag unbekannt (z. B. keine Eröffnung vor dem Stichtag)",
    "first_report_inflow": "Erster Report eines Depots im Zeitraum: nicht gebuchte Stücke als performanceneutrale Einlieferung gezählt",
    "first_report_inflow_unknown": "Erster Report eines Depots im Zeitraum nach Käufen ohne Stückzahl: Einlieferungswert nicht belegbar",
    "income_tax_unknown": "Ertrag ohne Abrechnung oder Steuermitteilung: Steuer unbekannt, Ertrag netto gezählt (bestätigen auf der Buchungsseite)",
    "opening_in_period": "Eröffnungsbestand im Zeitraum als performanceneutrale Einlage gezählt (frühere Historie unbelegt)",
}


@lru_cache(maxsize=1 << 16)
def _rational(text: str | None) -> RationalAmount | None:
    """Dezimaltext → exakter Wert; zwischengespeichert, weil dieselben Beträge mehrfach gelesen werden
    (RationalAmount ist unveränderlich)."""
    return RationalAmount.from_decimal(text) if text is not None else None


def _add(left: RationalAmount | None, right: RationalAmount | None) -> RationalAmount | None:
    return None if left is None or right is None else left + right


def _neg(value: RationalAmount | None) -> RationalAmount | None:
    return None if value is None else ZERO - value


class _Sum:
    """Summe bekannter Teile; merkt sich unbekannte Teile, statt sie als 0 zu zählen."""

    __slots__ = ("value", "known", "unknown", "events")

    def __init__(self):
        self.value = ZERO
        self.known = 0
        self.unknown = 0
        self.events: set[str] = set()

    def add(self, value: RationalAmount | None, event_id: str | None = None, *, incomplete: bool = False) -> None:
        if value is None:
            self.unknown += 1
        else:
            self.value = self.value + value
            self.known += 1
            if incomplete:
                self.unknown += 1
        if event_id:
            self.events.add(event_id)

    @property
    def completeness(self) -> str:
        if self.unknown and not self.known:
            return "unknown"
        return "incomplete" if self.unknown else "complete"

    @property
    def amount(self) -> RationalAmount | None:
        return None if self.unknown and not self.known else self.value


class _Notes:
    def __init__(self):
        self._items: dict[str, dict] = {}

    def add(self, code: str, event_id: str | None = None, instrument_id: str | None = None, count: int = 1) -> None:
        item = self._items.setdefault(code, {"count": 0, "events": [], "instruments": []})
        item["count"] += count
        if event_id and len(item["events"]) < _SAMPLE and event_id not in item["events"]:
            item["events"].append(event_id)
        if instrument_id and instrument_id not in item["instruments"]:
            item["instruments"].append(instrument_id)

    def result(self) -> tuple[PerformanceBridgeNote, ...]:
        return tuple(PerformanceBridgeNote(code, _NOTE_TEXT[code], item["count"], tuple(item["events"]),
                                           tuple(sorted(item["instruments"])))
                     for code, item in sorted(self._items.items()))


class _RateBook:
    """Wechselkurs = letzter Kurs am/vor dem Tag; gleichrangig abweichende Quellen → unbekannt."""

    def __init__(self, connection):
        self._connection = connection
        self._cache: dict[tuple[str, str, date], RationalAmount | None] = {}
        self._stale: set[tuple[str, str, date]] = set()

    def stale(self, source: str | None, target: str, day: date) -> bool:
        """V10-473: Liegt der verwendete Kurs mehr als sieben Tage vor dem Tag (Grenze des Depotbestands)?"""
        return (source, target, day) in self._stale

    def convert(self, amount: RationalAmount | None, source: str | None, target: str, day: date) -> RationalAmount | None:
        if amount is None or source is None:
            return None
        if source == target:
            return amount
        rate = self._rate(source, target, day)
        return amount * rate if rate is not None else None

    def _rate(self, source: str, target: str, day: date) -> RationalAmount | None:
        key = (source, target, day)
        if key not in self._cache:
            rows = self._connection.execute(
                "SELECT base_currency,quote_currency,as_of,rate_decimal FROM exchange_rates WHERE "
                "((base_currency=? AND quote_currency=?) OR (base_currency=? AND quote_currency=?)) "
                "AND as_of<=? AND completeness<>'unknown' ORDER BY as_of DESC",
                (source, target, target, source, day.isoformat())).fetchall()
            values = set()
            if rows:
                latest = rows[0]["as_of"]
                if (day - date.fromisoformat(latest)).days > RETURN_PRICE_MAX_AGE_DAYS:
                    self._stale.add(key)
                for row in rows:
                    if row["as_of"] != latest:
                        break
                    rate = RationalAmount.from_decimal(row["rate_decimal"])
                    values.add(rate if row["base_currency"] == source else RationalAmount(1) / rate)
            self._cache[key] = next(iter(values)) if len(values) == 1 else None
        return self._cache[key]


@dataclass(frozen=True, slots=True)
class _Price:
    price: RationalAmount
    currency: str
    day: date
    source: str


class _PriceBook:
    """Kurspunkte je Wertpapier: Marktkurs, Reportkurs, Reportwert ÷ Stück, Handelskurs (Kurswert ÷ Stück).

    Maßgeblich ist das jüngste Datum am/vor dem Stichtag mit mindestens einem gültigen Kurspunkt; dort die beste
    Quelle ohne Widerspruch (D4: fortschreiben). Rohzeilen werden je Tag erst bei Bedarf in exakte Werte umgerechnet
    (gleiche Regeln wie beim vollständigen Umrechnen, aber nur für die tatsächlich abgefragten Tage)."""

    def __init__(self, connection):
        self._connection = connection
        self._splits = None
        self._raw: dict[str, tuple[list[date], dict[date, list[tuple]]]] = {}
        self._resolved: dict[tuple[str, date], dict[int, set[tuple[RationalAmount, str]]]] = {}
        self.conflict = False

    def adjust_for_date(self, instrument_id, price, day):
        if price is None:
            return None
        if self._splits is None:
            self._splits = SplitPriceAdjuster(self._connection)
        adjusted = self._splits.adjust(instrument_id, price.price, price.day, day)
        return replace(price, price=adjusted) if adjusted is not None else None

    def at(self, instrument_id: str, day: date) -> _Price | None:
        self.conflict = False
        loaded = self._raw.get(instrument_id)
        if loaded is None:
            loaded = self._raw[instrument_id] = self._load(instrument_id)
        days, raw = loaded
        position = bisect_right(days, day)
        while position:
            position -= 1
            latest = days[position]
            key = (instrument_id, latest)
            points = self._resolved.get(key)
            if points is None:
                points = self._resolved[key] = self._resolve(raw[latest])
            if points:
                break
        else:
            return None
        return self._pick(points, latest)

    def after(self, instrument_id: str, day: date, max_days: int) -> _Price | None:
        """Frühester gültiger Kurspunkt nach ``day``, höchstens ``max_days`` Tage später (Monatswert der Rendite, wenn
        vor dem Stichtag kein frischer Kurs liegt, z. B. Depotauszug zum Monatsersten)."""
        self.conflict = False
        loaded = self._raw.get(instrument_id)
        if loaded is None:
            loaded = self._raw[instrument_id] = self._load(instrument_id)
        days, raw = loaded
        for later in days[bisect_right(days, day):]:
            if (later - day).days > max_days:
                break
            key = (instrument_id, later)
            points = self._resolved.get(key)
            if points is None:
                points = self._resolved[key] = self._resolve(raw[later])
            historical_points = {rank: values for rank, values in points.items() if rank != _PRICE_RANK["live"]}
            if historical_points:
                return self._pick(historical_points, later)
        return None

    def _pick(self, points, day: date) -> _Price | None:
        for rank, values in sorted(points.items()):
            if len(values) == 1:
                price, currency = next(iter(values))
                source = next(name for name, value in _PRICE_RANK.items() if value == rank)
                return _Price(price, currency, day, source)
        self.conflict = True
        return None

    @staticmethod
    def _resolve(entries) -> dict[int, set]:
        points: dict[int, set] = {}

        def put(source, price, currency):
            if price is None or not currency:
                return
            points.setdefault(_PRICE_RANK[source], set()).add((price, currency))

        for entry in entries:
            source = entry[0]
            if source in ("live", "market", "report"):
                put(source, _rational(entry[1]), entry[2])
            elif source == "report_value":
                quantity = _rational(entry[2])
                if quantity is not None and ZERO < quantity:
                    put(source, _rational(entry[1]) / quantity, entry[3])
            else:  # trade
                _source, kind, quantity_text, cash, components = entry
                quantity = _rational(quantity_text)
                if quantity is None or quantity == ZERO:
                    continue
                currencies = {row["currency"] for row in (*cash, *components)}
                if len(cash) == 0 or len(currencies) != 1 or any(row["amount_decimal"] is None for row in components):
                    continue
                total = sum((_rational(row["amount_decimal"]) for row in cash), ZERO)
                costs = sum((_rational(row["amount_decimal"]) for row in components), ZERO)
                gross = (ZERO - total - costs) if kind == "BUY" else (total + costs)
                if ZERO < gross:
                    magnitude = quantity if ZERO < quantity else ZERO - quantity
                    put(source, gross / magnitude, next(iter(currencies)))
        return points

    def _load(self, instrument_id: str):
        raw: dict[date, list[tuple]] = {}

        def add(day_text, entry):
            raw.setdefault(date.fromisoformat(day_text), []).append(entry)

        for row in self._connection.execute(
                "SELECT as_of,price_decimal,currency,source FROM market_prices WHERE instrument_id=? AND price_decimal IS NOT NULL "
                "AND completeness<>'unknown' AND (source<>'kurs-api:yahoo-live' OR as_of=?)",
                (instrument_id, date.today().isoformat())):
            add(row["as_of"], ("live" if row["source"] == "kurs-api:yahoo-live" else "market", row["price_decimal"], row["currency"]))
        for row in self._connection.execute(
                "SELECT s.as_of,p.price_decimal,p.price_currency,p.price_date,p.market_value_decimal,p.market_value_currency,"
                "p.quantity_decimal FROM depot_report_positions p JOIN depot_report_snapshots s ON s.report_id=p.report_id "
                "WHERE p.instrument_id=?", (instrument_id,)):
            add(row["price_date"] or row["as_of"], ("report", row["price_decimal"], row["price_currency"]))
            if row["market_value_decimal"] is not None:
                add(row["as_of"], ("report_value", row["market_value_decimal"], row["quantity_decimal"],
                                   row["market_value_currency"]))
        trades = self._connection.execute(
            "SELECT e.event_id,e.kind,p.quantity_decimal,p.effective_date FROM positions p JOIN events e ON e.event_id=p.event_id "
            "WHERE p.instrument_id=? AND p.quantity_decimal IS NOT NULL AND e.kind IN ('BUY','SELL','REDEMPTION')",
            (instrument_id,)).fetchall()
        # Geldpositionen und Kosten aller Handelsvorgänge gesammelt laden (statt zwei Abfragen je Handel).
        trade_ids = list(dict.fromkeys(trade["event_id"] for trade in trades))
        cash_by_event: dict[str, list] = {}
        for row in _rows_for(self._connection, "SELECT event_id,amount_decimal,currency FROM positions "
                                               "WHERE event_id IN ({marks}) AND currency IS NOT NULL", trade_ids):
            cash_by_event.setdefault(row["event_id"], []).append(row)
        costs_by_event: dict[str, list] = {}
        for row in _rows_for(self._connection, "SELECT event_id,amount_decimal,currency FROM event_components "
                                               "WHERE event_id IN ({marks}) AND component_type IN ('fee','tax')", trade_ids):
            costs_by_event.setdefault(row["event_id"], []).append(row)
        for trade in trades:
            add(trade["effective_date"], ("trade", trade["kind"], trade["quantity_decimal"],
                                          cash_by_event.get(trade["event_id"], []), costs_by_event.get(trade["event_id"], [])))
        return sorted(raw), raw


# --- Zwischenspeicher je Datenstand -------------------------------------------------------------------------------
# Ergebnisse von Brücke und Zahlungen je Store, Parameter und Datenstand. Der Stempel besteht aus der Datenrevision
# und einem Fingerabdruck von position_cash_types: Die Nachauswertung ergänzt dort Buchungsarten ohne neue
# Datenrevision (nur Einfügen; Löschen nur über die Rücknahme, die die Revision erhöht). Jede andere Änderung an
# gelesenen Daten erhöht die Datenrevision. Werte sind unveränderlich und werden geteilt.
_CACHE_SIZE = 8
_CACHE: "WeakKeyDictionary[object, OrderedDict]" = WeakKeyDictionary()
_CACHE_LOCK = Lock()
# Monatsrendite und Kapital je Monat (Geschwindigkeit 9. Dezember 2026): abgeschlossene Monate hängen nicht vom Stichtag
# ab; beim Blättern wird nur der Monat bis zum neuen Stichtag neu gerechnet. Je Store die letzten Datenstände/Depots.
_MONTH_CACHE: "WeakKeyDictionary[object, OrderedDict]" = WeakKeyDictionary()
_MONTH_CACHE_SIZE = 24  # 21.12.2026: alle Depotauswahlen der Vorberechnung über zwei Datenstände (Übernahme, s. u.)
# Übernahme über Datenstände (21.12.2026): Monate, die vor dem frühesten Datum einer protokollierten Änderung enden, gelten
# unverändert weiter. Abstand für Kurse bis 7 Tage nach Monatsende (Monatswert, Lieferungen) und einen Tag Reserve.
_CHANGE_MARGIN = timedelta(days=8)  # = RETURN_PRICE_MAX_AGE_DAYS (7, weiter unten definiert) + 1
# Protokollarten ohne Einfluss auf Bestände, Kurse, Vorgänge oder deren Einordnung (Steuer-/Kategorienpflege).
_CHANGE_IRRELEVANT = frozenset({"exemption_order", "tax_subject", "loss_pot_opening", "import_review_decision",
                                "tax_institution_setting", "tax_consumption", "cash_flow_category",
                                "cash_flow_category_rule", "event_category", "base_rate"})
# Protokollarten, deren Wirkung am Datum des Vorgangs bzw. Kurses beginnt; alle übrigen erzwingen eine volle Rechnung.
_CHANGE_DATED = frozenset({"market_price", "exchange_rate", "opening", "security_delivery", "capital_action",
                           "cash_flow_classification", "income_tax_confirmation", "event", "event_component", "correction",
                           "document_assignment"})
_CHANGE_DATE_KEYS = ("as_of", "effective_date", "booking_date", "trade_date", "value_date", "opening_date")
_CHANGE_EVENT_KEYS = ("event_id", "linked_event_id", "related_event_id", "target_event_id", "cash_event_id")


def _change_floor(connection, old_stamp: tuple, new_stamp: tuple) -> date | None:
    """Frühester Tag, ab dem sich Monatsrenditen zwischen zwei Datenständen geändert haben können (abzüglich Abstand);
    ``date.max`` = nichts Relevantes geändert; None = nicht sicher bestimmbar (dann alles neu rechnen).

    Nur wenn jede Revision dazwischen protokolliert ist (change_feed oder manual_change_log) und jeder Eintrag auf ein
    Datum zurückgeht. Nachgetragene Zahlungsarten (position_cash_types, ohne Revision) zählen über ihre Vorgänge."""
    (old_revision, old_count, old_last), (new_revision, new_count, new_last) = old_stamp, new_stamp
    if new_revision < old_revision or (old_last or 0) > (new_last or 0):
        return None
    days: list[date] = []
    quote_days: list[date] = []  # Kurse und Wechselkurse ändern keinen Bestand
    event_ids: set[str] = set()
    report_ids: set[str] = set()
    edited: set[str] = set()  # von Hand geändert: Der frühere Stand ist nicht mehr lesbar

    def collect(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in _CHANGE_DATE_KEYS and isinstance(item, str):
                    try:
                        days.append(date.fromisoformat(item[:10]))
                    except ValueError:
                        pass
                elif key in _CHANGE_EVENT_KEYS and isinstance(item, str):
                    event_ids.add(item)
                else:
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    if new_revision > old_revision:
        window = (old_revision, new_revision)
        logged = {row[0] for row in connection.execute(
            "SELECT data_revision FROM change_feed WHERE data_revision>? AND data_revision<=? UNION "
            "SELECT data_revision FROM manual_change_log WHERE data_revision>? AND data_revision<=?", window + window)}
        if len(logged) != new_revision - old_revision:
            return None
        for entity_type, entity_id in connection.execute(
                "SELECT entity_type,entity_id FROM change_feed WHERE data_revision>? AND data_revision<=?", window):
            if entity_type == "transaction":
                event_ids.add(entity_id)
            elif entity_type == "depot_report":
                row = connection.execute("SELECT as_of FROM depot_report_snapshots WHERE report_id=?", (entity_id,)).fetchone()
                if row is None:
                    return None
                days.append(date.fromisoformat(row[0]))
                report_ids.add(entity_id)
            elif entity_type != "import":
                return None
        for entity_type, entity_id, before, after in connection.execute(
                "SELECT entity_type,entity_id,before_json,after_json FROM manual_change_log "
                "WHERE data_revision>? AND data_revision<=?", window):
            if entity_type in _CHANGE_IRRELEVANT:
                continue
            if entity_type not in _CHANGE_DATED:
                return None
            found = len(days), len(event_ids)
            for text in (before, after):
                if text:
                    try:
                        collect(json.loads(text))
                    except ValueError:
                        return None
            if entity_type in ("market_price", "exchange_rate"):
                quote_days.extend(days[found[0]:])
                del days[found[0]:]
                if not quote_days:
                    return None
                continue
            for candidate in (entity_id, f"delivery-{entity_id}"):
                if connection.execute("SELECT 1 FROM events WHERE event_id=?", (candidate,)).fetchone() is not None:
                    event_ids.add(candidate)
            if entity_type in ("event", "correction", "capital_action", "security_delivery"):
                edited.update(event_ids)
            if (len(days), len(event_ids)) == found:
                return None  # kein Datum und kein Vorgang zum Eintrag: Wirkung unbekannt
    if (new_count, new_last) != (old_count, old_last):
        added = connection.execute("SELECT COUNT(*) FROM position_cash_types WHERE rowid>?", (old_last or 0,)).fetchone()[0]
        if new_count - old_count != added:
            return None  # Zahlungsarten entfernt oder ersetzt
        event_ids.update(row[0] for row in connection.execute(
            "SELECT DISTINCT p.event_id FROM position_cash_types t JOIN positions p ON p.position_id=t.position_id "
            "WHERE t.rowid>?", (old_last or 0,)))
    for event_id in event_ids:
        row = connection.execute(
            "SELECT min(d) FROM (SELECT booking_date d FROM events WHERE event_id=?1 UNION ALL SELECT trade_date FROM events "
            "WHERE event_id=?1 UNION ALL SELECT value_date FROM events WHERE event_id=?1 UNION ALL "
            "SELECT effective_date FROM positions WHERE event_id=?1) WHERE d IS NOT NULL", (event_id,)).fetchone()
        if row is None or row[0] is None:
            return None  # Vorgang entfernt (Rücknahme): Datum nicht mehr lesbar
        days.append(date.fromisoformat(row[0][:10]))
    # V10-497: Ein Abgang, den ein Report schon vor der Buchung ausweist, wirkt ab diesem Report. Neue Buchungen und Reports
    # können das herstellen oder aufheben; dann zählen die Monate ab dem letzten Report, der das Wertpapier noch nannte.
    changed_stock = {tuple(row) for event_id in event_ids for row in connection.execute(
        "SELECT account_id,instrument_id,effective_date FROM positions WHERE event_id=? AND instrument_id IS NOT NULL", (event_id,))}
    changed_stock.update(tuple(row) for report_id in report_ids for row in connection.execute(
        "SELECT s.depot_account_id,p.instrument_id,s.as_of FROM depot_report_snapshots s JOIN depot_report_positions p ON p.report_id=s.report_id "
        "WHERE s.report_id=? AND p.instrument_id IS NOT NULL", (report_id,)))
    for account_id, instrument_id, day in changed_stock:
        named = connection.execute(
            "SELECT MAX(s.as_of) FROM depot_report_snapshots s JOIN depot_report_positions p ON p.report_id=s.report_id "
            "WHERE s.depot_account_id=? AND p.instrument_id=? AND p.quantity_decimal<>'0' AND s.as_of<?", (account_id, instrument_id, day)).fetchone()[0]
        if named is not None and connection.execute(
                "SELECT 1 FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of>? AND as_of<? LIMIT 1",
                (account_id, named, day)).fetchone() is not None:
            days.append(date.fromisoformat(named))
    # V10-506: Dasselbe für Teilverkäufe. Ein vollständiger Report betrifft auch Wertpapiere, die er nicht nennt.
    from portman_v10.infrastructure.sqlite_store import SQLiteStore

    states: dict[str, tuple] = {}

    def report_state(depot):
        if depot not in states:
            states[depot] = SQLiteStore._outflows_and_gaps(connection, depot)
        return states[depot]

    edited_stock = {(row[0], row[1]) for event_id in edited for row in connection.execute(
        "SELECT account_id,instrument_id FROM positions WHERE event_id=? AND instrument_id IS NOT NULL", (event_id,))}
    changed_reports = [tuple(row) for report_id in report_ids for row in connection.execute(
        "SELECT depot_account_id,as_of FROM depot_report_snapshots WHERE report_id=?", (report_id,))]
    touched_stock = {(account_id, instrument_id): day for account_id, instrument_id, day in sorted(changed_stock, key=lambda entry: entry[2])}
    for depot, as_of in changed_reports:
        for instrument_id in report_state(depot)[1]:
            touched_stock[depot, instrument_id] = max(as_of, touched_stock.get((depot, instrument_id), ""))
    for (depot, instrument_id), latest in touched_stock.items():
        days.extend(date.fromisoformat(before) for before, report_day, matched in report_state(depot)[1].get(instrument_id, ())
                    if report_day < latest and (matched or (depot, instrument_id) in edited_stock))
    if days:
        # V10-473: Der erste Report eines Wertpapiers kann alle Buchungen davor belegen (V10-350) und eine Buchung davor den
        # Abgleich mit ihm auflösen oder herstellen. Dann ändern sich die Monate ab der ersten Stückbewegung.
        changed = min(days).isoformat()
        first_movement = connection.execute(
            "SELECT MIN(moved.first_day) FROM (SELECT account_id,instrument_id,MIN(effective_date) first_day FROM positions "
            "WHERE instrument_id IS NOT NULL GROUP BY account_id,instrument_id) moved JOIN ("
            "SELECT s.depot_account_id,p.instrument_id,MIN(s.as_of) first_report FROM depot_report_snapshots s "
            "JOIN depot_report_positions p ON p.report_id=s.report_id GROUP BY s.depot_account_id,p.instrument_id) reported "
            "ON reported.depot_account_id=moved.account_id AND reported.instrument_id=moved.instrument_id "
            "WHERE reported.first_report>=? AND moved.first_day<?", (changed, changed)).fetchone()[0]
        if first_movement is not None:
            days.append(date.fromisoformat(first_movement))
    if quote_days:
        # V10-506: Ein früh ausgewiesener Verkauf zählt am Reporttag, sein Erlös wird zum Kurs des Zahltags umgerechnet.
        first_quote = (min(quote_days) - _CHANGE_MARGIN).isoformat()
        for depot, in connection.execute("SELECT DISTINCT depot_account_id FROM depot_report_snapshots WHERE complete=1").fetchall():
            for (event_id, _instrument), report_day in report_state(depot)[0].items():
                if connection.execute("SELECT 1 FROM positions WHERE event_id=? AND effective_date>=? LIMIT 1", (event_id, first_quote)).fetchone():
                    days.append(date.fromisoformat(report_day))
    days.extend(quote_days)
    if not days:
        return date.max
    return min(days) - _CHANGE_MARGIN


def _cache_stamp(connection) -> tuple:
    revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
    count, last = connection.execute("SELECT COUNT(*),MAX(rowid) FROM position_cash_types").fetchone()
    return revision, count, last


def _cache_get(store, key):
    with _CACHE_LOCK:
        entries = _CACHE.get(store)
        if entries is None or key not in entries:
            return None
        entries.move_to_end(key)
        return entries[key]


def _cache_put(store, key, value) -> None:
    with _CACHE_LOCK:
        entries = _CACHE.setdefault(store, OrderedDict())
        entries[key] = value
        entries.move_to_end(key)
        while len(entries) > _CACHE_SIZE:
            entries.popitem(last=False)


# Gemeinsame Bausteine je Datenstand (21.12.2026): Fondsgebühren und Brücke rechnen für „alle Depots“ und jedes Depot
# einzeln über dieselben Zeiträume. Die Vorgänge eines Zeitraums hängen nicht von der Depotauswahl ab, die Positionen
# eines Depots sind der Ausschnitt aus dem Abruf aller Depots. Je Store nur der jüngste Datenstand.
_SHARED: "WeakKeyDictionary[object, tuple]" = WeakKeyDictionary()
_SHARED_SIZE = 96  # Vorberechnung: rund 15 Stichtage, 14 Gebührenzeiträume und einige Brückenzeiträume


def _shared(store, stamp, key, compute):
    with _CACHE_LOCK:
        entry = _SHARED.get(store)
        if entry is not None and entry[0] == stamp and key in entry[1]:
            return entry[1][key]
    value = compute()
    with _CACHE_LOCK:
        entry = _SHARED.get(store)
        if entry is None or entry[0] != stamp:
            entry = _SHARED[store] = (stamp, {})
        entry[1][key] = value
        while len(entry[1]) > _SHARED_SIZE:  # beliebige Zeiträume der Oberfläche begrenzen; älteste zuerst
            del entry[1][next(old for old in entry[1] if old not in (("events-all",), ("report-days",)))]  # Gesamtbündel bleibt
    return value


def _report_days(store, connection) -> dict[tuple[str, str, str], str]:
    """V10-505: (Vorgang, Depot, Wertpapier) → Reporttag für Stücke, die ein Report schon vor ihrer Buchung ausweist.

    Der Bestand ändert sich an diesem Tag; Zu- und Abfluss zählen deshalb dort und nicht erst am Buchungstag."""
    def compute():
        depots = [row[0] for row in connection.execute("SELECT DISTINCT depot_account_id FROM depot_report_snapshots WHERE complete=1")]
        return {(event_id, depot, instrument): day for depot in depots
                for (event_id, instrument), day in store._outflows_shown_earlier(connection, depot).items()}
    return _shared(store, _cache_stamp(connection), ("report-days",), compute)


def _events_between(store, connection, start: date, end: date) -> list[tuple[str, str]]:
    """(Vorgang, Tag) aller Positionen in (start, end], vorzeitig ausgewiesene Stücke zusätzlich an ihrem Reporttag."""
    first, last = start.isoformat(), end.isoformat()
    rows = [(row[0], row[1]) for row in connection.execute(
        "SELECT event_id,effective_date FROM positions WHERE effective_date>? AND effective_date<=?", (first, last))]
    rows += [(key[0], day) for key, day in _report_days(store, connection).items() if first < day <= last]
    return rows


def _shared_holdings(store, stamp, day, depot_ids, all_depot_ids, include_costs):
    """Depotpositionen am Tag für ``depot_ids`` aus dem gemeinsamen Abruf aller Depots (ohne Reportverlauf)."""
    if not depot_ids:
        return ()
    if not set(depot_ids) <= set(all_depot_ids):
        return store.get_depot_holdings(day, depot_ids, include_history=False, include_costs=include_costs).items
    items = _shared(store, stamp, ("holdings", day, tuple(all_depot_ids), include_costs),
                    lambda: store.get_depot_holdings(day, tuple(all_depot_ids), include_history=False,
                                                     include_costs=include_costs).items)
    if set(depot_ids) == set(all_depot_ids):
        return items
    wanted = set(depot_ids)
    return tuple(item for item in items if item.account_id in wanted)


def _valued_holdings(store, stamp, day, depot_ids):
    """Depotpositionen mit derselben Bewertung wie Bestand und Gewichtung (Nutzerentscheidung 29.12.2026); eigener Abruf je
    Depotauswahl, weil dort ein gemeinsamer Kurs je Wertpapier über genau die gewählten Depots gilt."""
    if not depot_ids:
        return ()
    return _shared(store, stamp, ("valued", day, tuple(sorted(depot_ids))),
                   lambda: store.get_depot_holdings(day, tuple(depot_ids), include_history=False, include_costs=False,
                                                    include_evidence=False).items)


def _quotes(items) -> dict:
    return {(item.account_id, item.instrument_id): item.valuation for item in items
            if item.valuation is not None and item.valuation.market_value is not None and item.valuation.currency}


def _shared_events(store, connection, stamp, start, end, currency):
    """(Vorgangskennungen, vorbereitetes Bündel) für ``_Builder.preloaded_*`` im Zeitraum (start, end].

    22.12.2026: Das Bündel hängt nur von den Kennungen ab (``_load_events``), nicht vom Zeitraum; es wird je Datenstand
    einmal für alle Vorgänge geladen. ``_process_events`` liest daraus nur die Kennungen des Zeitraums (Dashboard-Brücke:
    je Depotauswahl ein anderer Anfang)."""
    def load_all():
        event_ids = [row[0] for row in connection.execute("SELECT DISTINCT event_id FROM positions")]
        loader = _Builder(store, connection, start, end, set(), False, currency)
        loaded = loader._load_events(event_ids)
        return loaded, loader.movement_types, loader.tax_confirmed, loader.net_reports

    def compute():
        return list(dict.fromkeys(event_id for event_id, _day in _events_between(store, connection, start, end)))
    bundle = _shared(store, stamp, ("events-all",), load_all)
    return _shared(store, stamp, ("events", start, end), compute), bundle


def _chunks(values):
    values = list(values)
    for index in range(0, len(values), _CHUNK):
        yield values[index:index + _CHUNK]


def _rows_for(connection, sql: str, ids) -> list:
    rows = []
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        rows.extend(connection.execute(sql.format(marks=marks), chunk).fetchall())
    return rows


def build_performance_bridge(store, date_from: date, date_to: date, account_ids: tuple[str, ...] = (),
                             currency: str = "EUR") -> PerformanceBridge:
    """Berechnet die Brücke für die gewählten Konten (leer = alle, auch deaktivierte)."""
    if not isinstance(date_from, date) or not isinstance(date_to, date) or not date_from < date_to:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Anfangsstichtag muss vor dem Endstichtag liegen")
    if not isinstance(currency, str) or len(currency) != 3 or currency != currency.upper():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Berichtswährung muss ein dreistelliger Währungscode sein")
    account_ids = tuple(dict.fromkeys(account_ids))
    connection = store.connect()
    try:
        stamp = _cache_stamp(connection)
        revision = stamp[0]
        accounts = {row["account_id"]: row["kind"] for row in connection.execute("SELECT account_id,kind FROM accounts")}
    finally:
        connection.close()
    missing = [account_id for account_id in account_ids if account_id not in accounts]
    if missing:
        raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {missing[0]}")
    cache_key = ("bridge", date_from, date_to, tuple(sorted(account_ids)), currency, stamp)
    cached = _cache_get(store, cache_key)
    if cached is not None:
        return cached
    perimeter = set(account_ids) if account_ids else set(accounts)
    all_selected = not account_ids
    cash_ids = tuple(sorted(account_id for account_id in perimeter if accounts[account_id] == "cash"))
    depot_ids = tuple(sorted(account_id for account_id in perimeter if accounts[account_id] == "position"))
    holdings = {day: _valued_holdings(store, stamp, day, depot_ids) for day in (date_from, date_to)}
    overviews = {day: store.get_overview(day, cash_ids).lines if cash_ids else () for day in (date_from, date_to)}

    connection = store.connect()
    try:
        if connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0] != revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden während der Berechnung geändert")
        builder = _Builder(store, connection, date_from, date_to, perimeter, all_selected, currency)
        builder.quotes = {day: _quotes(items) for day, items in holdings.items()}
        builder.exact_flows = True
        builder.preloaded_event_ids, builder.preloaded_event_bundle = _shared_events(
            store, connection, stamp, date_from, date_to, currency)
        bridge = builder.build(revision, tuple(sorted(perimeter)), cash_ids, depot_ids, holdings, overviews)
        if _cache_stamp(connection) == stamp:  # nur speichern, wenn sich während der Berechnung nichts geändert hat
            _cache_put(store, cache_key, bridge)
        return bridge
    finally:
        connection.close()


class _Builder:
    def __init__(self, store, connection, date_from, date_to, perimeter, all_selected, currency, *, payments_only=False):
        self.store = store
        # Reiter „Zahlungen“ liest nur Erträge, Gebühren und Steuern; neutrale Bewegungen und Fremdwährungsflüsse entfallen.
        self.payments_only = payments_only
        self.c = connection
        self.quantityless: dict[tuple[str | None, str], list[date]] = {}
        self.movement_types: dict[str, frozenset[str]] = {}
        self.tax_confirmed: set[str] = set()
        self.net_reports: set[str] = set()
        self.date_from = date_from
        self.date_to = date_to
        self.perimeter = perimeter
        self.all_selected = all_selected
        self.currency = currency
        self.rates = _RateBook(connection)
        self.prices = _PriceBook(connection)
        self.notes = _Notes()
        # Monatsrendite (Geschwindigkeit 9. Dezember 2026): Vorgänge des Zeitraums vorab für alle Monate gelesen;
        # None = wie bisher je Brücke abfragen.
        self.preloaded_event_ids = None
        # Monatsrendite (Nutzerentscheidung 20.12.2026): ohne frischen Kurs am/vor dem Stichtag zählt der früheste Kurs
        # bis zu so vielen Tagen danach (0 = aus; die Performance-Brücke bleibt beim Kurs am/vor dem Stichtag).
        self.forward_price_days = 0
        self.preloaded_event_bundle = None
        # Bewertung aus dem Depotbestand je Stichtag (Performance-Brücke); leer = eigene Kurssuche (Monatsrendite).
        self.quotes: dict[date, dict] = {}
        # Nur Performance-Brücke (29.12.2026): Lieferungen zu Barkäufen werden nach allen Käufen gebucht, Fusionen nehmen den
        # Einstand mit. Die Monatsrechnung braucht das nicht: Sie überspringt solche Lieferungen über ``buy_delivery_ids``.
        self.exact_flows = False
        self.cash_buys: dict[tuple[str, str], list[tuple[date, str, RationalAmount | None]]] = {}
        self.deliveries: list[tuple] = []
        self.exchanges: dict[str, tuple] = {}
        self.shown_earlier: dict[str, dict[tuple[str, str], str]] = {}
        # V10-505: Vorgänge, deren Stücke ein Report schon vor der Buchung ausweist; sie zählen am Reporttag.
        self.shown_events: set[str] = set()
        self.categories = {name: {} for name in ("capital_gains", "realized_capital_gains", "earnings", "fees",
                                                 "taxes", "currency_gains", "neutral_transfers")}
        self.flows: dict[str, RationalAmount | None] = {}
        # Reiter Kapital: Vorgänge, deren Stückbewegung eine Ein-/Auslieferung ist (ohne Geld, erster Report).
        self.transfer_event_ids: set[str] = set()
        # Einlieferungen, die die Stücke zu bereits als Kauf gezählten Barkäufen ohne Stückzahl liefern (z. B. Sparplan
        # nur auf dem Girokonto, Stücke erst mit Eröffnung/Depotauszug): im Reiter Kapital kein zweiter Zufluss.
        self.buy_delivery_ids: set[tuple[str, str]] = set()
        # Kapitalmaßnahmen (Split, Fusion, Umtausch, Abspaltung, Bezugsrechte): Stücke ändern sich, Kapital fließt nicht.
        self.capital_action_ids: set[str] = set()
        # Umtausch, Fusion und Abspaltung ohne Geld: Stückänderung je Wertpapier (Monatsrendite wertneutral, 20.12.2026)
        self.capital_exchanges: dict[str, list[tuple[str, RationalAmount | None]]] = {}
        # Bezugsrechte (Zuteilung/Verfall): eigene Papiere ohne Kurs, im Monat ohne Gewicht (Nutzerentscheidung 20.12.2026)
        self.rights_event_ids: set[str] = set()
        self.fifo_ops: list[tuple[date, str, str, str, RationalAmount | None, RationalAmount | None]] = []
        self.neutral_in = _Sum()
        self.neutral_out = _Sum()
        self.foreign_flows: dict[str, _Sum] = {}
        self.entries: list[tuple] = []
        self.event_days: dict[str, date] = {}
        # V10-196: je Ertragsvorgang Art (dividend/interest/other) und Nettobetrag (Gutschrift in Berichtswährung).
        self.income_info: dict[str, tuple[str, RationalAmount | None]] = {}
        # 12.12.2026: nachgetragene Beträge von Käufen/Verkäufen ohne Geldbuchung (manual_trade_amounts, klein).
        self.manual_amounts = {row["event_id"]: (row["amount_decimal"], row["currency"]) for row in connection.execute(
            "SELECT event_id,amount_decimal,currency FROM manual_trade_amounts")}
        # 13.12.2026: Verkäufe, deren Erlös die Bank für Depotgebühren einbehalten hat (purpose 'fee', Migration 0069).
        self.fee_sales = {row[0] for row in connection.execute(
            "SELECT event_id FROM manual_trade_amounts WHERE purpose='fee'")}

    # --- Kategorien -------------------------------------------------------------------------------------------------
    def _put(self, category: str, key: tuple[str | None, str | None, str | None], value, event_id=None, *, incomplete=False):
        self.categories[category].setdefault(key, _Sum()).add(value, event_id, incomplete=incomplete)
        if event_id and category in ("earnings", "fees", "taxes"):
            # Reiter „Zahlungen“: dieselben Beträge je Vorgang und Tag wie in der Brücke.
            self.entries.append((category, key, value, event_id, self.event_days.get(event_id), incomplete))

    def _in_period(self, day_text: str) -> bool:
        day = date.fromisoformat(day_text)
        return self.date_from < day <= self.date_to

    def _depot_in_scope(self, depot_id: str | None) -> bool:
        return depot_id in self.perimeter if depot_id is not None else self.all_selected

    def _flow(self, instrument_id: str, value: RationalAmount | None) -> None:
        self.flows[instrument_id] = _add(self.flows.get(instrument_id, ZERO), value)

    def _neutral(self, key, value, event_id):
        if self.payments_only:
            return
        self._put("neutral_transfers", key, value, event_id)
        if value is None:
            self.neutral_in.add(None)
        elif ZERO < value:
            self.neutral_in.add(value)
        elif value < ZERO:
            self.neutral_out.add(ZERO - value)

    # --- Bewertung --------------------------------------------------------------------------------------------------
    def _value_cash(self, lines, day):
        result = []
        for line in lines:
            if line.instrument_id is not None:
                continue
            original = _rational(line.value.text) if line.value is not None else None
            value = self.rates.convert(original, line.currency, self.currency, day)
            if original is not None and value is None:
                self.notes.add("fx_rate_missing")
            if original is None:
                self.notes.add("cash_unknown")
            if line.completeness == "incomplete":
                self.notes.add("cash_incomplete")
            status = "unknown" if value is None else ("reported" if line.completeness == "complete" else "calculated")
            result.append(PerformanceValuationLine(line.account_id, None, None, original, line.currency, None, None, None,
                                                   None, value, status))
        return result

    @staticmethod
    def _own_report_price(item) -> _Price | None:
        if item.report_as_of is None:
            return None
        if item.price is not None and item.price_currency:
            return _Price(_rational(item.price.text), item.price_currency, item.price_date or item.report_as_of, "report")
        quantity = item.report_quantity
        if item.market_value is not None and item.market_value_currency and quantity is not None and ZERO < quantity:
            return _Price(_rational(item.market_value.text) / quantity, item.market_value_currency, item.report_as_of,
                          "report_value")
        return None

    def _value_holdings(self, items, day):
        complete_reports = {row["depot_account_id"] for row in self.c.execute(
            "SELECT DISTINCT depot_account_id FROM depot_report_snapshots WHERE complete=1 AND as_of<=?", (day.isoformat(),))}
        result = []
        for item in items:
            quantity = item.current_quantity
            if item.status == "unknown" and quantity is None and item.account_id in complete_reports:
                quantity = ZERO  # V10-182: im vollständigen Report nicht enthalten und nichts gebucht → 0 Stück
            if item.status == "conflict" or quantity is None:
                self.notes.add("value_unknown", instrument_id=item.instrument_id)
                result.append(PerformanceValuationLine(item.account_id, item.instrument_id, None, None, None, None, None,
                                                       None, None, None, "unknown"))
                continue
            if quantity == ZERO:
                continue
            reported_today = item.status == "reported" and item.report_as_of == day
            quote = self.quotes.get(day, {}).get((item.account_id, item.instrument_id))
            if quote is not None:
                result.append(self._quoted_line(item, quantity, quote, day, reported_today))
                continue
            if reported_today and item.market_value is not None and item.market_value_currency:
                original = _rational(item.market_value.text)
                value = self.rates.convert(original, item.market_value_currency, self.currency, day)
                if value is None:
                    self.notes.add("fx_rate_missing", instrument_id=item.instrument_id)
                result.append(PerformanceValuationLine(
                    item.account_id, item.instrument_id, quantity, original, item.market_value_currency,
                    _rational(item.price.text) if item.price is not None else None, item.price_currency, item.price_date,
                    "report" if item.price is not None else None, value, "reported" if value is not None else "unknown"))
                continue
            price = self.prices.at(item.instrument_id, day)
            own = self._own_report_price(item)
            if own is not None and (price is None or price.day <= own.day):
                price = own  # jedes Depot vorrangig mit dem Kurs seines eigenen, mindestens gleich aktuellen Reports
            if self.forward_price_days and (price is None or (day - price.day).days > RETURN_PRICE_MAX_AGE_DAYS):
                later = self.prices.after(item.instrument_id, day, self.forward_price_days)
                if later is not None:
                    price = later
            price = self.prices.adjust_for_date(item.instrument_id, price, day)
            if price is None:
                self.notes.add("price_conflict" if self.prices.conflict else "value_unknown", instrument_id=item.instrument_id)
                result.append(PerformanceValuationLine(item.account_id, item.instrument_id, quantity, None, None, None, None,
                                                       None, None, None, "unknown"))
                continue
            original = quantity * price.price
            value = self.rates.convert(original, price.currency, self.currency, day)
            if value is None:
                self.notes.add("fx_rate_missing", instrument_id=item.instrument_id)
            elif self.rates.stale(price.currency, self.currency, day):
                self.notes.add("fx_rate_stale", instrument_id=item.instrument_id)
            if price.day < day:
                self.notes.add("price_forward_filled", instrument_id=item.instrument_id)
            status = "unknown" if value is None else ("reported" if reported_today and price.day == day else "calculated")
            result.append(PerformanceValuationLine(item.account_id, item.instrument_id, quantity, original, price.currency,
                                                   price.price, price.currency, price.day, price.source, value, status))
        return result

    def _quoted_line(self, item, quantity, quote, day, reported_today) -> PerformanceValuationLine:
        value = self.rates.convert(quote.market_value, quote.currency, self.currency, day)
        if value is None:
            self.notes.add("fx_rate_missing", instrument_id=item.instrument_id)
        elif self.rates.stale(quote.currency, self.currency, day):
            self.notes.add("fx_rate_stale", instrument_id=item.instrument_id)
        if quote.price_date is not None and quote.price_date < day:
            self.notes.add("price_forward_filled", instrument_id=item.instrument_id)
        original, currency = ((quantity * quote.price, quote.price_currency) if quote.price is not None
                              else (quote.market_value, quote.currency))
        status = "unknown" if value is None else ("reported" if reported_today and quote.price_date in (None, day) else "calculated")
        return PerformanceValuationLine(item.account_id, item.instrument_id, quantity, original, currency, quote.price,
                                        quote.price_currency, quote.price_date,
                                        "market" if quote.source == "api" else quote.source, value, status)

    # --- Vorgänge ---------------------------------------------------------------------------------------------------
    def _load_events(self, event_ids=None):
        if event_ids is None:
            event_ids = dict.fromkeys(event_id for event_id, _day in _events_between(self.store, self.c, self.date_from, self.date_to))
        event_ids = list(event_ids)
        events = {row["event_id"]: row for row in _rows_for(
            self.c, "SELECT event_id,kind,booking_date FROM events WHERE event_id IN ({marks})", event_ids)}
        positions: dict[str, list] = {}
        report_days = _report_days(self.store, self.c)
        for row in _rows_for(self.c, "SELECT * FROM positions WHERE event_id IN ({marks}) ORDER BY position_id", event_ids):
            day = report_days.get((row["event_id"], row["account_id"], row["instrument_id"])) if report_days else None
            positions.setdefault(row["event_id"], []).append(row if day is None else {**dict(row), "effective_date": day})
        components: dict[str, list] = {}
        for row in _rows_for(self.c, "SELECT event_id,component_type,component_subtype,amount_decimal,currency "
                                     "FROM event_components WHERE event_id IN ({marks}) ORDER BY component_id", event_ids):
            components.setdefault(row["event_id"], []).append(row)
        attributions: dict[str, set] = {}
        for row in _rows_for(self.c, "SELECT DISTINCT event_id,depot_account_id,instrument_id FROM event_instrument_attributions "
                                     "WHERE event_id IN ({marks})", event_ids):
            attributions.setdefault(row["event_id"], set()).add((row["depot_account_id"], row["instrument_id"]))
        classifications: dict[str, str] = {}
        for row in _rows_for(self.c, "SELECT event_id,classification FROM cash_flow_classifications WHERE event_id IN ({marks}) "
                                     "ORDER BY (source_kind='manual'), revision", event_ids):
            classifications[row["event_id"]] = row["classification"]  # letzte Zeile gewinnt: manuell, höchste Revision
        handlers = ",".join(f"'{name}'" for name in _SALE_HANDLERS)
        wanted = set(event_ids)
        # V10-436: Belegart zuerst; Verkaufsbelege gibt es wenige, die Vorgänge sind viele.
        sale_documents = {row[0] for row in self.c.execute(
            "SELECT DISTINCT ed.event_id FROM event_documents ed WHERE ed.document_id IN ("
            f"SELECT document_id FROM import_job_documents WHERE handler_id IN ({handlers}))")} & wanted
        reversals = {row[0] for row in _rows_for(
            self.c, "SELECT DISTINCT cash_event_id FROM dividend_reversal_links WHERE cash_event_id IN ({marks})", event_ids)}
        self.movement_types = cash_types_by_event(self.c, event_ids)
        self.tax_confirmed = {row[0] for row in _rows_for(
            self.c, "SELECT event_id FROM income_tax_confirmations WHERE event_id IN ({marks})", event_ids)}
        # Prüfbefund 2: Vorgänge, deren Belege ausschließlich Deka-Quartalsberichte sind (nur Nettobetrag gedruckt).
        net_events = [row[0] for row in self.c.execute(
            "SELECT DISTINCT event_id FROM event_documents WHERE document_id IN ("
            f"SELECT document_id FROM import_job_documents WHERE plugin_id='{_NET_REPORT_PLUGIN}')") if row[0] in wanted]
        self.net_reports = {row[0] for row in _rows_for(
            self.c, "SELECT ed.event_id FROM event_documents ed LEFT JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                    "WHERE ed.event_id IN ({marks}) GROUP BY ed.event_id "
                    f"HAVING SUM(jd.plugin_id='{_NET_REPORT_PLUGIN}')>0 AND SUM(COALESCE(jd.plugin_id,'')<>'{_NET_REPORT_PLUGIN}')=0",
            net_events)}
        ordered = sorted(event_ids, key=lambda event_id: (events[event_id]["booking_date"], event_id))
        return ordered, events, positions, components, attributions, classifications, sale_documents, reversals

    def _cash_sum(self, rows) -> RationalAmount | None:
        total = ZERO
        for row in rows:
            total = _add(total, self.rates.convert(_rational(row["amount_decimal"]), row["currency"], self.currency,
                                                   date.fromisoformat(row["effective_date"])))
        return total

    def _component_sum(self, rows, component_type, day) -> RationalAmount | None:
        total = ZERO
        for row in rows:
            if row["component_type"] == component_type:
                total = _add(total, self.rates.convert(_rational(row["amount_decimal"]), row["currency"], self.currency, day))
        return total

    def _cashless_amount(self, event_id, event_components, day) -> RationalAmount | None:
        """12.12.2026: Betrag (ohne Vorzeichen) eines Vorgangs ohne Geldbuchung – nachgetragener Betrag, sonst der eindeutige
        gedruckte Abrechnungsbetrag (trade_value/settlement_amount), sonst unbekannt (nicht 0)."""
        manual = self.manual_amounts.get(event_id)
        if manual is not None:
            return self.rates.convert(_rational(manual[0]), manual[1], self.currency, day)
        printed = unique_printed_settlement(event_components)
        if printed is None:
            return None
        return self.rates.convert(_rational(printed[0]), printed[1], self.currency, day)

    def _facts(self, event_id, event, rows, event_components, event_attributions, classifications, sale_documents, reversals):
        cash_all = [row for row in rows if row["currency"] is not None]
        raw_cash = sum((_rational(row["amount_decimal"]) for row in cash_all), ZERO)
        return EventFacts(
            kind=event["kind"],
            cash_sign=(raw_cash.numerator > 0) - (raw_cash.numerator < 0) if cash_all else 0,
            has_stock=any(row["instrument_id"] is not None for row in rows),
            attributed=bool(event_attributions),
            sale_document=event_id in sale_documents,
            dividend_reversal=event_id in reversals,
            has_fee=any(row["component_type"] == "fee" for row in event_components),
            has_tax=any(row["component_type"] == "tax" for row in event_components),
            has_income_detail=any(row["component_type"] == "other" for row in event_components),
            classification=classifications.get(event_id),
            movement_types=self.movement_types.get(event_id, frozenset()),
            net_report_only=event_id in self.net_reports,
        )

    def _process_events(self):
        if self.preloaded_event_bundle is None:
            (ordered, events, positions, components, attributions, classifications,
             sale_documents, reversals) = self._load_events(self.preloaded_event_ids)
        else:
            (bundle, movement_types, tax_confirmed, net_reports) = self.preloaded_event_bundle
            month_ids = set(self.preloaded_event_ids or ())
            all_ordered, all_events, all_positions, all_components, all_attributions, all_classifications, all_sales, all_reversals = bundle
            ordered = [event_id for event_id in all_ordered if event_id in month_ids]
            events = {event_id: all_events[event_id] for event_id in ordered}
            positions = {event_id: all_positions[event_id] for event_id in ordered if event_id in all_positions}
            components = {event_id: all_components[event_id] for event_id in ordered if event_id in all_components}
            attributions = {event_id: all_attributions[event_id] for event_id in ordered if event_id in all_attributions}
            classifications = {event_id: all_classifications[event_id] for event_id in ordered
                               if event_id in all_classifications}
            sale_documents = all_sales & month_ids
            reversals = all_reversals & month_ids
            self.movement_types = {event_id: movement_types[event_id] for event_id in ordered
                                   if event_id in movement_types}
            self.tax_confirmed = tax_confirmed & month_ids
            self.net_reports = net_reports & month_ids
        self.shown_events = {key[0] for key in _report_days(self.store, self.c)}
        for event_id in ordered:
            event = events[event_id]
            rows = positions.get(event_id, [])
            cash_all = [row for row in rows if row["currency"] is not None]
            cash_in = [row for row in cash_all if row["account_id"] in self.perimeter and self._in_period(row["effective_date"])]
            stock_all = [row for row in rows if row["instrument_id"] is not None]
            stock_in = [row for row in stock_all if row["account_id"] in self.perimeter and self._in_period(row["effective_date"])]
            event_components = components.get(event_id, [])
            event_attributions = attributions.get(event_id, set())
            a_all = self._cash_sum(cash_all)
            a_in = self._cash_sum(cash_in)
            cash_day = min((date.fromisoformat(row["effective_date"]) for row in cash_all),
                           default=date.fromisoformat(event["booking_date"]))
            self.event_days[event_id] = cash_day
            fees = self._component_sum(event_components, "fee", cash_day)
            taxes = self._component_sum(event_components, "tax", cash_day)
            facts = self._facts(event_id, event, rows, event_components, event_attributions, classifications,
                                sale_documents, reversals)
            category, note = classify_event(facts)
            reinvested = None
            if not cash_all and category in ("buy", "sell"):
                # 12.12.2026: Kauf/Verkauf ohne Geldbuchung (z. B. FNZ, Lastschrift außerhalb): Betrag nachgetragen bzw.
                # gedruckt; vorher zählte die leere Geldseite als 0 (Kauf ohne Kapitaleinsatz).
                substitute = self._cashless_amount(event_id, event_components, cash_day)
                a_all = None if substitute is None else (ZERO - substitute if category == "buy" else substitute)
                if category == "sell" and event_id in self.fee_sales and substitute is not None:
                    # 13.12.2026: Erlös direkt für Depotgebühren verwendet (z. B. VL-Depot) – Gebühr, keine Entnahme:
                    # Verkaufserlös = Gebühr, kein Geld verlässt den Umfang.
                    a_all, fees = ZERO, _add(fees, substitute)
            elif not cash_all and category == "income" and stock_in:
                # 12.12.2026: Ausschüttung mit Wiederanlage ohne Geldbuchung (Deka, FNZ): Ertrag = gedruckter Betrag,
                # die neuen Anteile sind ein Kauf in dieser Höhe (sonst erschienen sie als Kursgewinn).
                # Prüfbefund 1 (12.12.2026): ohne eindeutigen Betrag (widersprüchlich, kein Kurs, mehrere Wertpapiere)
                # bleiben Ertrag und Kauf unbekannt – nicht 0, sonst stünde die Wiederanlage still im Kursgewinn.
                bought = tuple(sorted({row["instrument_id"] for row in stock_in if ZERO < _rational(row["quantity_decimal"])}))
                substitute = self._cashless_amount(event_id, event_components, cash_day) if len(bought) == 1 else None
                a_all = substitute
                reinvested = (bought, substitute) if bought else None
            if event["kind"] == "opening_balance" and (cash_in or stock_in):
                self.notes.add("opening_in_period", event_id)
            for row in () if self.payments_only else cash_in:
                if row["currency"] != self.currency:
                    self.foreign_flows.setdefault(row["currency"], _Sum()).add(self.rates.convert(
                        _rational(row["amount_decimal"]), row["currency"], self.currency, date.fromisoformat(row["effective_date"])))
            scoped = [(depot, instrument) for depot, instrument in event_attributions if self._depot_in_scope(depot)]
            cash_in_period = self._in_period(cash_day.isoformat())
            cash_key = (None, cash_in[0]["account_id"] if cash_in else None, None)
            if category in ("buy", "sell"):
                self._trade(event_id, category, stock_all, stock_in, scoped, cash_in_period, cash_day, a_all, a_in,
                            fees, taxes, cash_key)
            elif category in ("income", "fee", "tax"):
                belongs = bool(cash_in) or (bool(scoped) and cash_in_period)
                if not belongs:
                    continue
                instruments = {instrument for _depot, instrument in (scoped or event_attributions)}
                key = (next(iter(instruments)), None, None) if len(instruments) == 1 else cash_key
                if a_all is None:
                    self.notes.add("amount_unknown", event_id)
                if category == "income":
                    self.income_info[event_id] = (income_type(facts), a_all)
                    if reinvested is not None and not self.payments_only:
                        self._reinvest(event_id, stock_in, *reinvested)
                    if fees is None or taxes is None:
                        self.notes.add("amount_unknown", event_id)
                    if income_tax_documented(facts) or event_id in self.tax_confirmed:
                        self._put("earnings", key, _add(_add(a_all, taxes), fees), event_id)
                        self._put("taxes", key, taxes, event_id)
                    else:
                        # Nutzerentscheidung 19.11.2026: ohne Abrechnung/Steuermitteilung ist die Steuer unbekannt (nicht 0);
                        # Ertrag zählt netto und ist unvollständig, bis „keine Steuer“ bestätigt ist.
                        self.notes.add("income_tax_unknown", event_id)
                        self._put("earnings", key, _add(a_all, fees), event_id, incomplete=True)
                        self._put("taxes", key, None, event_id)
                    self._put("fees", key, fees, event_id)
                elif category == "fee":
                    paid = _neg(_add(a_all, taxes))
                    if facts.has_fee and paid is not None and fees is not None and paid != fees:
                        self.notes.add("component_mismatch", event_id)
                    self._put("fees", key, paid, event_id)
                    self._put("taxes", key, taxes, event_id)
                else:
                    paid = _neg(_add(a_all, fees))
                    if paid is not None and taxes is not None and paid != taxes:
                        self.notes.add("component_mismatch", event_id)
                    self._put("taxes", key, paid, event_id)
                    self._put("fees", key, fees, event_id)
                # Wiederangelegter Ertrag fließt in die Anteile (Kauf), nicht über ein Konto: kein neutraler Rest.
                residual = ZERO if reinvested is not None else (None if a_in is None or a_all is None else a_in - a_all)
                if residual != ZERO:
                    self._neutral(cash_key, residual, event_id)
            elif category == "stock_movement":
                self._stock_movement(event_id, stock_in, stock_all, event["kind"] == "opening_balance")
                if cash_in:
                    self._neutral(cash_key, a_in, event_id)
            elif category == "capital_action":
                self.capital_action_ids.add(event_id)
                if str(event["kind"]).startswith("RIGHTS_"):
                    self.rights_event_ids.add(event_id)
                split = self._pure_split(stock_all, stock_in, cash_all)
                if split is not None:
                    # Reiner Split: Stückänderung ohne Wert; FIFO skaliert die Lots, Mengenabgleich zählt sie mit.
                    day, instrument, delta = split
                    self.fifo_ops.append((day, event_id, "split", instrument, delta, None))
                else:
                    spin_off = event["kind"] == "capital_spin_off"
                    valued = spin_off and self.exact_flows and not cash_all and self._spin_off(event_id, stock_all, stock_in)
                    for row in stock_in:
                        if not valued:
                            self.fifo_ops.append((date.fromisoformat(row["effective_date"]), event_id, "unknown",
                                                  row["instrument_id"], None, None))
                        self.notes.add("capital_action", event_id, row["instrument_id"])
                    if not spin_off:
                        self._note_exchange(event_id, stock_all, stock_in)
                    # Weisen Reports beider Seiten verschiedene Tage aus, liegt nur eine Hälfte im Zeitraum: nicht bewertbar.
                    torn = event_id in self.shown_events and len(stock_in) != sum(row["account_id"] in self.perimeter for row in stock_all)
                    if not cash_all and not torn:
                        self.capital_exchanges[event_id] = [
                            (row["instrument_id"], ZERO if row["position_id"] == f"{event_id}:source" and spin_off
                             else _rational(row["quantity_decimal"])) for row in stock_in]
                if cash_in:
                    self._neutral(cash_key, a_in, event_id)
            else:
                if note and cash_in:
                    self.notes.add(note, event_id)
                if cash_in:
                    self._neutral(cash_key, a_in, event_id)

    def _spin_off(self, event_id, stock_all, stock_in) -> bool:
        """V10-473: Die Quelle behält ihre Stücke. Der Kurswert der neuen Stücke geht wertneutral von ihr auf sie über.

        False ohne Kurs des neuen Wertpapiers (höchstens sieben Tage vor oder nach der Abspaltung)."""
        source = [row for row in stock_in if row["position_id"] == f"{event_id}:source"]
        target = [row for row in stock_in if row["position_id"] == f"{event_id}:destination"]
        if len(source) != 1 or len(target) != 1 or len(stock_all) != 2:
            return False
        day, instrument = date.fromisoformat(target[0]["effective_date"]), target[0]["instrument_id"]
        price = self.prices.at(instrument, day)
        if price is None or (day - price.day).days > RETURN_PRICE_MAX_AGE_DAYS:
            price = self.prices.after(instrument, day, RETURN_PRICE_MAX_AGE_DAYS)
        price = self.prices.adjust_for_date(instrument, price, day)
        quantity = _rational(target[0]["quantity_decimal"])
        value = self.rates.convert(quantity * price.price, price.currency, self.currency, day) if price and quantity else None
        if value is None:
            return False
        self._flow(source[0]["instrument_id"], ZERO - value)
        self._flow(instrument, value)
        self.fifo_ops.append((day, event_id, "spin_out", source[0]["instrument_id"], None, value))
        self.fifo_ops.append((day, event_id, "buy", instrument, quantity, value))
        return True

    @staticmethod
    def _pure_split(stock_all, stock_in, cash_all):
        """(Tag, Wertpapier, Stückänderung) einer Kapitalmaßnahme, die nur Stücke eines Wertpapiers in einem Depot
        ändert und kein Geld bewegt (Split, Gratisaktien); sonst None (z. B. Abspaltung, Umtausch, Barausgleich)."""
        if cash_all or not stock_all or len(stock_in) != len(stock_all):
            return None
        if len({row["instrument_id"] for row in stock_all}) != 1 or len({row["account_id"] for row in stock_all}) != 1:
            return None
        delta = ZERO
        for row in stock_all:
            quantity = _rational(row["quantity_decimal"])
            if quantity is None:
                return None
            delta = delta + quantity
        day = min(date.fromisoformat(row["effective_date"]) for row in stock_all)
        return day, stock_all[0]["instrument_id"], delta

    def _trade(self, event_id, category, stock_all, stock_in, scoped, cash_in_period, cash_day, a_all, a_in,
               fees, taxes, cash_key):
        gross = None
        if a_all is not None and fees is not None and taxes is not None:
            gross = (ZERO - a_all - fees - taxes) if category == "buy" else (a_all + fees + taxes)
        if stock_all:
            quantities: dict[str, RationalAmount] = {}
            for row in stock_in:
                quantities[row["instrument_id"]] = quantities.get(row["instrument_id"], ZERO) + _rational(row["quantity_decimal"])
            depot_day = min((date.fromisoformat(row["effective_date"]) for row in stock_in), default=None)
            instruments = {instrument: quantity for instrument, quantity in quantities.items() if quantity != ZERO}
        else:
            depot_day = cash_day if cash_in_period and scoped else None
            instruments = {instrument: None for _depot, instrument in scoped}
            if instruments and category == "buy":
                self.notes.add("purchase_without_quantity", event_id)
            if depot_day is not None:
                for depot, instrument in scoped:
                    self.quantityless.setdefault((depot, instrument), []).append(depot_day)
                    if category == "buy" and len(scoped) == 1:
                        self.cash_buys.setdefault((depot, instrument), []).append((depot_day, event_id, gross))
        # Brücke und Zahlungen: Gebühren und Steuern bleiben am Zahltag, auch wenn die Stücke schon früher ausgewiesen sind.
        apart = event_id in self.shown_events and (self.exact_flows or self.payments_only)
        own = {row["instrument_id"] for row in stock_all if row["account_id"] in self.perimeter} if apart else set()
        if apart and depot_day is None and cash_in_period and len(own) == 1:
            key = (next(iter(own)), None, None)
            self._put("fees", key, fees, event_id)
            self._put("taxes", key, taxes, event_id)
            self._neutral(cash_key if cash_key[1] else key, _add(_add(a_in, fees), taxes), event_id)
            return
        if apart and depot_day is not None and not cash_in_period:
            fees = taxes = ZERO
        if depot_day is None or not instruments:
            if a_in != ZERO:
                self._neutral(cash_key, a_in, event_id)
            return
        if len(instruments) > 1:
            self.notes.add("ambiguous_instrument", event_id)
            for instrument in instruments:
                self._flow(instrument, None)
                self.fifo_ops.append((depot_day, event_id, "unknown", instrument, None, None))
            self._neutral(cash_key, None, event_id)
            return
        (instrument, quantity), = instruments.items()
        if gross is None:
            self.notes.add("amount_unknown", event_id, instrument)
        magnitude = None if quantity is None else (quantity if ZERO < quantity else ZERO - quantity)
        self._flow(instrument, gross if category == "buy" else _neg(gross))
        self.fifo_ops.append((depot_day, event_id, category, instrument, magnitude, gross))
        key = (instrument, None, None)
        self._put("fees", key, fees, event_id)
        self._put("taxes", key, taxes, event_id)
        depot_effect = gross if category == "buy" else _neg(gross)
        residual = _add(_add(_add(a_in, depot_effect), fees), taxes)
        if residual != ZERO:
            self._neutral(cash_key if cash_key[1] else key, residual, event_id)

    def _reinvest(self, event_id, stock_in, instruments, amount):
        """Wiederanlage: Kauf der neuen Anteile in Höhe des Ertrags (kein Geldfluss über ein Konto im Umfang).
        amount None (Betrag unbekannt) → Fluss und Posten unbekannt."""
        for instrument in instruments:
            quantity = sum((_rational(row["quantity_decimal"]) for row in stock_in if row["instrument_id"] == instrument), ZERO)
            day = min(date.fromisoformat(row["effective_date"]) for row in stock_in if row["instrument_id"] == instrument)
            self._flow(instrument, amount)
            if amount is None:
                self.fifo_ops.append((day, event_id, "unknown", instrument, None, None))
            else:
                self.fifo_ops.append((day, event_id, "buy", instrument, quantity, amount))

    def _delivers_cash_buys(self, depot: str, instrument: str, day: date, opening: bool = False) -> bool:
        """Liefert eine Einlieferung am ``day`` die Stücke zu Barkäufen ohne Stückzahl (Zuordnung Depot + Wertpapier) seit
        der letzten Stückbuchung dieses Wertpapiers in diesem Depot? (Nutzerentscheidung 20.12.2026)

        Eine Eröffnung liefert auch Stücke zu älteren Barkäufen, spätere Käufe mit Stückzahl ändern daran nichts; nur eine
        frühere Einlieferung oder Eröffnung hat sie schon geliefert (29.12.2026)."""
        delivered = "AND event_id IN (SELECT event_id FROM events WHERE kind IN ('opening_balance','DELIVERY_INBOUND'))" if opening else ""
        last = self.c.execute(
            f"SELECT MAX(effective_date) FROM positions WHERE account_id=? AND instrument_id=? AND effective_date<? {delivered}",
            (depot, instrument, day.isoformat())).fetchone()[0]
        return self.c.execute(
            "SELECT 1 FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
            "WHERE a.depot_account_id=? AND a.instrument_id=? AND e.booking_date>? AND e.booking_date<=? "
            "AND NOT EXISTS(SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.instrument_id IS NOT NULL) LIMIT 1",
            (depot, instrument, last or "", day.isoformat())).fetchone() is not None

    def _stock_movement(self, event_id, stock_in, stock_all, opening_balance=False):
        quantities: dict[str, tuple[RationalAmount, date]] = {}
        depots: dict[str, set[str]] = {}
        for row in stock_in:
            day = date.fromisoformat(row["effective_date"])
            previous = quantities.get(row["instrument_id"], (ZERO, day))
            quantities[row["instrument_id"]] = (previous[0] + _rational(row["quantity_decimal"]), min(previous[1], day))
            depots.setdefault(row["instrument_id"], set()).add(row["account_id"])
        for instrument, (quantity, day) in quantities.items():
            opening = opening_balance and len(depots[instrument]) == 1
            if opening:
                quantity = quantity - self._booked_before(next(iter(depots[instrument])), instrument, day)
            if quantity == ZERO:
                continue
            price = self.prices.at(instrument, day)
            if (self.forward_price_days or self.exact_flows) and (price is None or (day - price.day).days > RETURN_PRICE_MAX_AGE_DAYS):
                # Monatsrendite: Ein-/Auslieferung ohne frischen Kurs mit dem frühesten Kurs bis 7 Tage danach (z. B.
                # erste Depotbewertung nach dem Depotübertrag; Nutzerentscheidung 20.12.2026)
                price = self.prices.after(instrument, day, RETURN_PRICE_MAX_AGE_DAYS) or price
            price = self.prices.adjust_for_date(instrument, price, day)
            magnitude = quantity if ZERO < quantity else ZERO - quantity
            value = self.rates.convert(magnitude * price.price, price.currency, self.currency, day) if price else None
            if value is None:
                self.notes.add("price_conflict" if self.prices.conflict else "value_unknown", event_id, instrument)
            inbound = ZERO < quantity
            if self.exact_flows and inbound and len({row["account_id"] for row in stock_all if row["instrument_id"] == instrument}) == 1:
                self.deliveries.append((day, event_id, instrument, next(iter(depots[instrument])), magnitude, value, opening))
                continue
            self._flow(instrument, value if inbound else _neg(value))
            self.fifo_ops.append((day, event_id, "buy" if inbound else "sell", instrument, magnitude, value))
            self.transfer_event_ids.add(event_id)
            # Übertrag zwischen eigenen Depots: Das Kapital geht beim abgebenden Depot ab und muss hier ankommen; er liefert
            # keine Stücke zu Barkäufen (29.12.2026).
            transfer = len({row["account_id"] for row in stock_all if row["instrument_id"] == instrument}) > 1
            if inbound and not transfer and len(depots[instrument]) == 1 and self._delivers_cash_buys(
                    next(iter(depots[instrument])), instrument, day, opening):
                self.buy_delivery_ids.add((event_id, instrument))
            self._neutral((instrument, None, None), value if inbound else _neg(value), event_id)

    def _booked_before(self, depot: str, instrument: str, day: date) -> RationalAmount:
        """Schon vorhandene Stücke des Depots: Eine Eröffnung nennt den ganzen Bestand, nicht nur neue Stücke.

        V10-473: Maßgeblich ist der belegte Bestand des Vortags (auch aus Reports), sonst die Summe der Buchungen."""
        known, _incomplete = self._stock_before(depot, instrument, day)
        if known is not None:
            return known
        return sum((_rational(row[0]) for row in self.c.execute(
            "SELECT quantity_decimal FROM positions WHERE account_id=? AND instrument_id=? AND effective_date<? "
            "AND quantity_decimal IS NOT NULL", (depot, instrument, day.isoformat()))), ZERO)

    def _stock_before(self, depot: str, instrument: str, day: date) -> tuple[RationalAmount | None, bool]:
        """Bestand laut Index vor dem Tag (None = nicht belegt) und ob er unvollständig ist (Kauf ohne Stückzahl)."""
        row = self.c.execute(
            "SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<? "
            "ORDER BY as_of DESC LIMIT 1", (depot, f"INSTRUMENT:{instrument}", day.isoformat())).fetchone()
        if row is None:
            return None, False
        return (_rational(row["value_decimal"]) if row["completeness"] == "complete" else None), row["completeness"] == "incomplete"

    def _book_deliveries(self) -> None:
        """Einlieferungen nach allen Käufen buchen: Stücke zu Barkäufen ohne Stückzahl sind mit dem Kauf schon bezahlt.

        Lieferung: Barkäufe seit der letzten Stückbuchung; Eröffnung: alle noch offenen Barkäufe des Depots. Liegt ein
        solcher Kauf vor dem Zeitraum, zählt der Rest bis zum Wert der Stücke als Einlieferung."""
        for day, event_id, instrument, depot, quantity, value, opening in sorted(self.deliveries, key=lambda item: item[:2]):
            last = None
            if not opening:
                last = self.c.execute("SELECT MAX(effective_date) FROM positions WHERE account_id=? AND instrument_id=? AND effective_date<?",
                                      (depot, instrument, day.isoformat())).fetchone()[0]
            open_buys = self.cash_buys.get((depot, instrument), [])
            paid = [buy for buy in open_buys if buy[0] <= day and (last is None or last < buy[0].isoformat())]
            rest = value
            if paid:
                self.cash_buys[(depot, instrument)] = [buy for buy in open_buys if buy not in paid]
                earlier = self.c.execute(
                    "SELECT 1 FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
                    "WHERE a.depot_account_id=? AND a.instrument_id=? AND e.booking_date>? AND e.booking_date<=? "
                    "AND NOT EXISTS(SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.instrument_id IS NOT NULL) LIMIT 1",
                    (depot, instrument, last or "", self.date_from.isoformat())).fetchone()
                spent = ZERO
                for _day, _event, amount in paid:
                    spent = _add(spent, amount)
                rest = ZERO if earlier is None else _add(value, _neg(spent))
            self._flow(instrument, rest)
            self.fifo_ops.append((day, event_id, "deliver" if paid else "buy", instrument, quantity, rest))
            self.transfer_event_ids.add(event_id)
            if rest != ZERO:
                self._neutral((instrument, None, None), rest, event_id)

    def _note_exchange(self, event_id, stock_all, stock_in) -> None:
        """Fusion/Umtausch mit genau einem abgegebenen und einem erhaltenen Wertpapier: Der Einstand geht über."""
        if not self.exact_flows or len(stock_in) != len(stock_all):
            return
        moved: dict[str, RationalAmount] = {}
        for row in stock_in:
            quantity = _rational(row["quantity_decimal"])
            if quantity is None:
                return
            moved[row["instrument_id"]] = moved.get(row["instrument_id"], ZERO) + quantity
        out = [item for item in moved.items() if item[1] < ZERO]
        into = [item for item in moved.items() if ZERO < item[1]]
        if len(out) == len(into) == 1:
            day = min(date.fromisoformat(row["effective_date"]) for row in stock_in)
            self.exchanges[event_id] = (day, out[0][0], ZERO - out[0][1], *into[0])

    def _ordered_ops(self) -> list[tuple]:
        """Vorgänge für den FIFO; am selben Tag Lieferungen nach ihren Käufen, Umtäusche danach in ihrer Abfolge."""
        ranks: dict[str, int] = {}

        def rank(event_id, seen=()):
            if event_id not in ranks:
                day, source = self.exchanges[event_id][:2]
                before = [rank(other, (*seen, event_id)) for other, entry in self.exchanges.items()
                          if other not in (*seen, event_id) and entry[0] == day and entry[3] == source]
                ranks[event_id] = 1 + max(before, default=1)
            return ranks[event_id]
        operations = [(op[0], 1 if op[2] == "deliver" or op[1] in self.shown_events else 0, op[1], *op[2:]) for op in self.fifo_ops if op[1] not in self.exchanges]
        operations += [(entry[0], rank(event_id), event_id, "exchange", entry[1], None, None) for event_id, entry in self.exchanges.items()]
        return sorted(operations, key=lambda op: op[:3])

    def _first_report_inflows(self, depot_ids):
        """D9: Erster Report eines Depots im Zeitraum = performanceneutrale Ein-/Auslieferung der nicht gebuchten Stücke.

        Nicht gebucht = Reportbestand − gebuchter Bestand am Reporttag, bewertet mit dem Reportwert je Stück. Gab es im
        Zeitraum bis zum Reporttag Käufe ohne Stückzahl für dieses Depot und Wertpapier, ist der Anteil nicht belegbar.
        V10-473: Dasselbe gilt für spätere Reports, die von Vorbestand und Buchungen abweichen (``report_difference``)."""
        first = {row["depot_account_id"]: date.fromisoformat(row["first_day"]) for row in self.c.execute(
            "SELECT depot_account_id,MIN(as_of) first_day FROM depot_report_snapshots GROUP BY depot_account_id")}
        marks = ",".join("?" for _ in depot_ids)
        points = self.c.execute(
            "SELECT b.account_id,b.instrument_id,b.as_of,b.value_decimal FROM balance_index b "
            f"WHERE b.account_id IN ({marks}) AND b.instrument_id IS NOT NULL AND b.as_of>? AND b.as_of<=? AND b.completeness='complete' "
            "AND EXISTS (SELECT 1 FROM depot_report_snapshots s WHERE s.depot_account_id=b.account_id AND s.as_of=b.as_of) "
            "ORDER BY b.as_of,b.account_id,b.instrument_id",
            (*depot_ids, self.date_from.isoformat(), self.date_to.isoformat())).fetchall() if depot_ids else ()
        unknown_purchases = None
        for point in points:
            depot, instrument, day = point["account_id"], point["instrument_id"], date.fromisoformat(point["as_of"])
            first_report = first.get(depot) == day
            unexplained, open_purchase = self._unbooked_stock(depot, instrument, day, _rational(point["value_decimal"]))
            if unexplained is None or unexplained == ZERO:
                continue
            if not first_report:
                if unknown_purchases is None:
                    unknown_purchases = self.store._unknown_purchase_keys(self.c)
                # Nur Käufe seit dem vorigen Report (mit Buchungsfrist): Frühere Stücke hat dieser schon ausgewiesen.
                previous = self.c.execute("SELECT MAX(as_of) FROM depot_report_snapshots WHERE depot_account_id=? AND as_of<?",
                                          (depot, day.isoformat())).fetchone()[0]
                since = date.fromisoformat(previous) - timedelta(days=RETURN_PRICE_MAX_AGE_DAYS)
                purchases = [*self.quantityless.get((depot, instrument), ()),
                             *(date.fromisoformat(key[2]) for key in unknown_purchases if key[:2] == (depot, instrument))]
                if open_purchase or any(since <= purchase <= day for purchase in purchases) or self._cash_purchase_before(
                        depot, instrument, since):
                    continue  # Stücke zu einem gezählten Kauf ohne Stückzahl: kein zweiter Zufluss
            event_id = f"{'first-report' if first_report else 'report'}:{depot}" + ("" if first_report else f":{day.isoformat()}")
            self.notes.add("first_report_inflow" if first_report else "report_difference", event_id, instrument)
            if first_report and (open_purchase or any(purchase <= day for purchase in self.quantityless.get((depot, instrument), ()))):
                self.notes.add("first_report_inflow_unknown", event_id, instrument)
                self._flow(instrument, None)
                self.fifo_ops.append((day, event_id, "unknown", instrument, None, None))
                self._neutral((instrument, None, None), None, event_id)
                continue
            inbound = ZERO < unexplained
            magnitude = unexplained if inbound else ZERO - unexplained
            unit = self._report_unit(depot, instrument, day, _rational(point["value_decimal"]))
            value = magnitude * unit if unit is not None else None
            if value is None:
                self.notes.add("value_unknown", event_id, instrument)
            self._flow(instrument, value if inbound else _neg(value))
            self.fifo_ops.append((day, event_id, "buy" if inbound else "sell", instrument, magnitude, value))
            self.transfer_event_ids.add(event_id)
            self._neutral((instrument, None, None), value if inbound else _neg(value), event_id)

    def _cash_purchase_before(self, depot: str, instrument: str, since: date) -> bool:
        """Zugeordnete Belastung ohne Stückzahl von ``since`` bis zum Beginn des Zeitraums (Kauf kurz vor dem Monatswechsel)."""
        return self.c.execute(
            "SELECT 1 FROM event_instrument_attributions a JOIN positions cash ON cash.event_id=a.event_id AND cash.instrument_id IS NULL "
            "WHERE a.depot_account_id=? AND a.instrument_id=? AND cash.amount_decimal LIKE '-%' AND cash.effective_date>=? "
            "AND cash.effective_date<=? AND NOT EXISTS (SELECT 1 FROM positions stock WHERE stock.event_id=a.event_id "
            "AND stock.quantity_decimal IS NOT NULL) LIMIT 1",
            (depot, instrument, since.isoformat(), self.date_from.isoformat())).fetchone() is not None

    def _unbooked_stock(self, depot: str, instrument: str, day: date, stock: RationalAmount | None):
        """Bestand laut Report abzüglich Vortagsbestand und Buchungen des Tages; ohne belegten Vortag abzüglich aller
        Buchungen. Zweiter Wert: Der Vortagsbestand ist wegen eines Kaufs ohne Stückzahl offen."""
        if self.c.execute(
                "SELECT 1 FROM opening_entries o JOIN positions p ON p.position_id=o.position_id WHERE p.account_id=? AND p.instrument_id=? "
                "AND o.effective_date=? LIMIT 1", (depot, instrument, day.isoformat())).fetchone():
            return ZERO, False
        before, incomplete = self._stock_before(depot, instrument, day)
        since = day.isoformat()
        if before is None:
            # Ein Eröffnungsbestand nennt den ganzen Bestand: Buchungen davor sind darin enthalten.
            since = self.c.execute(
                "SELECT MAX(p.effective_date) FROM positions p JOIN events e ON e.event_id=p.event_id WHERE p.account_id=? "
                "AND p.instrument_id=? AND e.kind='opening_balance' AND p.effective_date<=?",
                (depot, instrument, day.isoformat())).fetchone()[0] or ""
        booked = before if before is not None else ZERO
        for row in self.c.execute(
                "SELECT p.quantity_decimal FROM positions p JOIN events e ON e.event_id=p.event_id WHERE p.account_id=? AND p.instrument_id=? "
                "AND p.effective_date>=? AND p.effective_date<=? AND p.quantity_decimal IS NOT NULL "
                "AND NOT (e.kind='capital_spin_off' AND p.position_id=e.event_id||':source')",
                (depot, instrument, since, day.isoformat())):
            booked = booked + _rational(row[0])
        if stock is None:
            return None, incomplete
        # Schon ausgewiesene, erst später gebuchte Umtausche und Abgänge: Ihren Wert zählt der gebuchte Vorgang.
        if depot not in self.shown_earlier:
            self.shown_earlier[depot] = self.store._outflows_shown_earlier(self.c, depot)
        for (event_id, shown), report_day in self.shown_earlier[depot].items():
            if shown == instrument and report_day == day.isoformat():
                for row in self.c.execute("SELECT quantity_decimal FROM positions WHERE event_id=? AND account_id=? AND instrument_id=? "
                                          "AND quantity_decimal IS NOT NULL", (event_id, depot, instrument)):
                    booked = booked + _rational(row[0])
        return stock - booked, incomplete

    def _report_unit(self, depot: str, instrument: str, day: date, stock: RationalAmount | None) -> RationalAmount | None:
        """Wert je Stück am Reporttag: Kurs des Depotbestands, sonst Reportwert dieses Depots, sonst der letzte Kurs."""
        quote = self.quotes.get(day, {}).get((depot, instrument))
        if quote is not None and stock is not None and ZERO < stock:
            return self.rates.convert(quote.market_value / stock, quote.currency, self.currency, day)
        own = self.c.execute(
            "SELECT p.market_value_decimal,p.market_value_currency,p.quantity_decimal FROM depot_report_positions p "
            "JOIN depot_report_snapshots s ON s.report_id=p.report_id WHERE s.depot_account_id=? AND s.as_of=? AND p.instrument_id=? "
            "AND p.market_value_decimal IS NOT NULL AND p.market_value_currency IS NOT NULL ORDER BY s.report_id LIMIT 1",
            (depot, day.isoformat(), instrument)).fetchone()
        quantity = _rational(own["quantity_decimal"]) if own is not None else None
        if quantity is not None and ZERO < quantity:
            return self.rates.convert(_rational(own["market_value_decimal"]) / quantity, own["market_value_currency"], self.currency, day)
        price = self.prices.adjust_for_date(instrument, self.prices.at(instrument, day), day)
        return self.rates.convert(price.price, price.currency, self.currency, day) if price else None

    # --- Zusammenbau ------------------------------------------------------------------------------------------------
    def build(self, revision, account_ids, cash_ids, depot_ids, holdings, overviews) -> PerformanceBridge:
        start_lines = self._value_cash(overviews[self.date_from], self.date_from) + \
            self._value_holdings(holdings[self.date_from], self.date_from)
        end_lines = self._value_cash(overviews[self.date_to], self.date_to) + \
            self._value_holdings(holdings[self.date_to], self.date_to)
        self._process_events()
        self._book_deliveries()
        self._first_report_inflows(depot_ids)

        def by_instrument(lines):
            values: dict[str, _Sum] = {}
            quantities: dict[str, RationalAmount | None] = {}
            for line in lines:
                if line.instrument_id is None:
                    continue
                values.setdefault(line.instrument_id, _Sum()).add(line.value)
                quantities[line.instrument_id] = _add(quantities.get(line.instrument_id, ZERO), line.quantity)
            return {key: (total.amount if total.completeness == "complete" else None) for key, total in values.items()}, quantities

        start_values, start_quantities = by_instrument(start_lines)
        end_values, end_quantities = by_instrument(end_lines)
        fifos = {instrument: PeriodFifo(start_quantities.get(instrument, ZERO), start_values.get(instrument, ZERO))
                 for instrument in set(start_values) | set(end_values) | set(self.flows) | {op[3] for op in self.fifo_ops}}
        for _day, _rank, event_id, operation, instrument, quantity, value in self._ordered_ops():
            fifo = fifos[instrument]
            if operation == "exchange":
                _when, source, given, target, received = self.exchanges[event_id]
                basis, proven = fifo.move_out(given)
                fifos[target].move_in(received, basis, proven)
                self._flow(source, _neg(basis))
                self._flow(target, basis)
            elif operation == "deliver":
                fifo.deliver(quantity, value)
            elif operation == "buy":
                fifo.buy(quantity, value)
            elif operation == "sell":
                fifo.sell(quantity, value)
            elif operation == "split":
                fifo.split(quantity)
            elif operation == "spin_out":
                fifo.spin_off(value)
            else:
                fifo.mark_unknown()
        held_basis = sold_basis = ZERO
        for instrument in sorted(fifos):
            key = (instrument, None, None)
            total = total_capital_gain(start_values.get(instrument, ZERO), end_values.get(instrument, ZERO),
                                       self.flows.get(instrument, ZERO))
            realized = fifos[instrument].realized
            if realized is None and total is not None and self.exact_flows and end_quantities.get(instrument, ZERO) == ZERO:
                # Nichts mehr im Bestand: Der ganze Kurserfolg ist realisiert, auch ohne Zuordnung einzelner Stücke.
                self._put("realized_capital_gains", key, total)
                proceeds = sum((op[5] for op in self.fifo_ops if op[3] == instrument and op[2] == "sell"), ZERO)
                sold_basis = sold_basis + proceeds - total
            elif realized is None:
                if fifos[instrument].has_sale:
                    self.notes.add("realized_split_unknown", instrument_id=instrument)
                self._put("realized_capital_gains", key, None)
                # Der Gesamtbetrag ist belegt, nur die Aufteilung nicht: als unvollständig zeigen statt im Rest verstecken.
                self._put("capital_gains", key, total, incomplete=True)
                if total is not None:
                    held_basis = held_basis + end_values.get(instrument, ZERO) - total
            else:
                if realized != ZERO or fifos[instrument].has_sale:
                    self._put("realized_capital_gains", key, realized)
                self._put("capital_gains", key, None if total is None else total - realized)
                sold_basis = sold_basis + fifos[instrument].sold_basis
                if total is not None:
                    held_basis = held_basis + end_values.get(instrument, ZERO) - (total - realized)

        # Währungsgewinne Cash (PP): Endwert − Anfangswert − Bewegungen je Fremdwährung, jeweils in Berichtswährung.
        foreign_currencies = set(self.foreign_flows) | {
            line.original_currency for line in (*start_lines, *end_lines)
            if line.instrument_id is None and line.original_currency not in (None, self.currency)}
        for foreign in sorted(foreign_currencies):
            start, end = _Sum(), _Sum()
            for lines, total in ((start_lines, start), (end_lines, end)):
                for line in lines:
                    if line.instrument_id is None and line.original_currency == foreign:
                        total.add(line.value)
            flows = self.foreign_flows.get(foreign, _Sum())
            gain = None
            if start.completeness == end.completeness == flows.completeness == "complete":
                gain = end.value - start.value - flows.value
            self._put("currency_gains", (None, None, foreign), gain)

        initial = _Sum()
        for line in start_lines:
            initial.add(line.value)
        final = _Sum()
        for line in end_lines:
            final.add(line.value)

        def category(name, sums):
            total = _Sum()
            positions = []
            for (instrument, account, foreign), part in sorted(sums.items(), key=lambda entry: tuple(v or "" for v in entry[0])):
                total.add(part.amount, incomplete=part.completeness == "incomplete")
                total.events |= part.events
                if part.amount == ZERO and part.completeness == "complete":
                    continue
                positions.append(PerformanceBridgePosition(instrument, account, foreign, part.amount, part.completeness,
                                                           len(part.events)))
            return total, PerformanceBridgeCategory(name, total.amount if sums else ZERO,
                                                    total.completeness if sums else "complete", tuple(positions),
                                                    {"capital_gains": held_basis, "realized_capital_gains": sold_basis}.get(name))

        built = {name: category(name, sums) for name, sums in self.categories.items()}
        order = ("capital_gains", "realized_capital_gains", "earnings", "fees", "taxes", "currency_gains", "neutral_transfers")
        categories = (
            PerformanceBridgeCategory("initial_value", initial.amount, initial.completeness),
            *(built[name][1] for name in order),
            PerformanceBridgeCategory("final_value", final.amount, final.completeness),
        )
        difference = None
        if initial.completeness == "complete" and final.completeness == "complete":
            explained = initial.value
            for name in order:
                amount = built[name][1].amount
                if amount is None:
                    continue
                explained = explained - amount if name in ("fees", "taxes") else explained + amount
            difference = final.value - explained
        if initial.amount is None or final.amount is None:
            completeness = "unknown"
        elif all(item.completeness == "complete" for item in categories) and difference == ZERO:
            completeness = "complete"
        else:
            completeness = "incomplete"
        return PerformanceBridge(
            self.date_from, self.date_to, self.currency, account_ids, revision, categories, difference, completeness,
            self.neutral_in.amount, self.neutral_out.amount, tuple(start_lines), tuple(end_lines), self.notes.result())


def get_income_tax_status(store, event_id: str):
    """Steuerbeleg eines Vorgangs mit denselben Einordnungsregeln wie die Brücke (Umfang: alle Konten)."""
    from portman_v10.application.contracts import IncomeTaxStatus

    connection = store.connect()
    try:
        if connection.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Buchung nicht gefunden")
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        accounts = {row[0] for row in connection.execute("SELECT account_id FROM accounts")}
        builder = _Builder(store, connection, date.min, date.max, accounts, True, "EUR")
        (_ordered, events, positions, components, attributions, classifications,
         sale_documents, reversals) = builder._load_events([event_id])
        facts = builder._facts(event_id, events[event_id], positions.get(event_id, []), components.get(event_id, []),
                               attributions.get(event_id, set()), classifications, sale_documents, reversals)
        confirmation = connection.execute("SELECT confirmed_at FROM income_tax_confirmations WHERE event_id=?",
                                          (event_id,)).fetchone()
        return IncomeTaxStatus(event_id, classify_event(facts)[0] == "income", income_tax_documented(facts),
                               confirmation is not None, confirmation[0] if confirmation else None, revision)
    finally:
        connection.close()


def list_income_tax_candidates(store, year: int, account_ids: tuple[str, ...] = ()):
    """12.12.2026: Erträge eines Kalenderjahres ohne Abrechnung/Steuermitteilung (Brückenregel), bestätigt oder offen –
    Grundlage des Fensters „Daten nachtragen“ im Reiter Steuern. Mit account_ids nur Erträge mit Geldbuchung auf bzw.
    Zuordnung zu diesen Konten/Depots."""
    from portman_v10.application.contracts import IncomeTaxCandidate

    if not 1900 <= year <= 9999:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Jahr ungültig")
    connection = store.connect()
    try:
        accounts = {row[0] for row in connection.execute("SELECT account_id FROM accounts")}
        builder = _Builder(store, connection, date(year - 1, 12, 31), date(year, 12, 31), accounts, True, "EUR")
        event_ids = [row[0] for row in connection.execute(
            "SELECT event_id FROM events WHERE booking_date BETWEEN ? AND ?", (f"{year}-01-01", f"{year}-12-31"))]
        (ordered, events, positions, components, attributions, classifications,
         sale_documents, reversals) = builder._load_events(event_ids)
        confirmed = {row[0] for row in _rows_for(
            connection, "SELECT event_id FROM income_tax_confirmations WHERE event_id IN ({marks})", ordered)}
        selected = set(account_ids)
        result = []
        for event_id in ordered:
            rows = positions.get(event_id, [])
            facts = builder._facts(event_id, events[event_id], rows, components.get(event_id, []),
                                   attributions.get(event_id, set()), classifications, sale_documents, reversals)
            if classify_event(facts)[0] != "income" or income_tax_documented(facts):
                continue
            cash = [row for row in rows if row["currency"] is not None]
            linked = {row["account_id"] for row in rows} | {depot for depot, _instrument in attributions.get(event_id, set())}
            if selected and not selected & linked:
                continue
            currencies = {row["currency"] for row in cash}
            amount = (sum((_rational(row["amount_decimal"]) for row in cash), ZERO)
                      if cash and len(currencies) == 1 and all(row["amount_decimal"] is not None for row in cash) else None)
            printed = None if cash else unique_printed_settlement(components.get(event_id, []))
            if printed is not None:
                # Prüfbefund 6: Ertrag ohne Geldbuchung (Wiederanlage) – Betrag laut Beleg wie in Kapital/Rendite.
                amount, currencies = _rational(printed[0]), {printed[1]}
            instruments = {instrument for _depot, instrument in attributions.get(event_id, set()) if instrument}
            result.append(IncomeTaxCandidate(
                event_id, date.fromisoformat(events[event_id]["booking_date"]), amount,
                next(iter(currencies)) if len(currencies) == 1 else None,
                next(iter(instruments)) if len(instruments) == 1 else None,
                cash[0]["account_id"] if cash else None, event_id in confirmed))
        return tuple(sorted(result, key=lambda item: (item.booking_date, item.event_id)))
    finally:
        connection.close()


def set_income_tax_confirmation(store, event_id: str, confirmed: bool, expected_data_revision: int):
    """Bestätigt („keine Steuer einbehalten“) bzw. hebt die Bestätigung auf; nur für Erträge ohne Steuerbeleg."""
    from datetime import datetime

    status = get_income_tax_status(store, event_id)
    if confirmed and (not status.is_income or status.tax_documented):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                               "Bestätigung nur für Erträge ohne Abrechnung oder Steuermitteilung möglich")
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte neu laden")
        current = connection.execute("SELECT confirmed_at FROM income_tax_confirmations WHERE event_id=?", (event_id,)).fetchone()
        if confirmed == (current is not None):
            return status  # unverändert
        new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
        now = datetime.now().astimezone().isoformat()
        if confirmed:
            connection.execute("INSERT INTO income_tax_confirmations(event_id,confirmed_at,data_revision) VALUES(?,?,?)",
                               (event_id, now, new_revision))
            store._record_manual_change(connection, new_revision, "income_tax_confirmation", event_id, "create", None,
                                        {"no_tax": True, "confirmed_at": now})
        else:
            connection.execute("DELETE FROM income_tax_confirmations WHERE event_id=?", (event_id,))
            store._record_manual_change(connection, new_revision, "income_tax_confirmation", event_id, "delete",
                                        {"no_tax": True, "confirmed_at": current[0]}, None)
    return get_income_tax_status(store, event_id)


PAYMENT_MODES = {"earnings": "earnings", "dividends": "earnings", "interest": "earnings", "fees": "fees", "taxes": "taxes"}
_INCOME_TYPE_BY_MODE = {"dividends": "dividend", "interest": "interest"}


def _period_key(day: date, granularity: str) -> str:
    if granularity == "month":
        return f"{day.year}-{day.month:02d}"
    if granularity == "quarter":
        return f"{day.year}-Q{(day.month - 1) // 3 + 1}"
    return str(day.year)


def _period_keys(date_from: date, date_to: date, granularity: str) -> tuple[str, ...]:
    """Perioden (Monat/Quartal/Jahr) der Tage date_from+1 … date_to in zeitlicher Reihenfolge."""
    first = date_from + timedelta(days=1)
    keys: list[str] = []
    month = date(first.year, first.month, 1)
    while month <= date_to:
        key = _period_key(max(month, first), granularity)
        if key not in keys:
            keys.append(key)
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return tuple(keys)


def build_payments(store, date_from: date, date_to: date, mode: str = "earnings", granularity: str = "year",
                   account_ids: tuple[str, ...] = (), currency: str = "EUR", net: bool = False):
    """Reiter „Zahlungen“: Erträge (alle, Dividenden, Zinsen), Gebühren oder Steuern je Zeitraum und Wertpapier/Konto.

    Einordnung, Umfang und Beträge exakt wie in der Brücke (Bewegungen ab dem Tag nach date_from); unbekannte
    Einzelwerte machen Zelle und Summe unvollständig, nie 0. Erträge brutto wie in der Brücke; netto (net=True)
    = tatsächliche Gutschrift nach Steuern und Gebühren. Kumulierte Summen je Periode laufen ab Zeitraumbeginn."""
    from portman_v10.application.contracts import PaymentEntry, PaymentRow, PaymentsReport

    if mode not in PAYMENT_MODES:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                               "Art muss earnings, dividends, interest, fees oder taxes sein")
    if net and PAYMENT_MODES[mode] != "earnings":
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Netto gibt es nur für Erträge")
    if granularity not in ("month", "quarter", "year"):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Zeitraster muss month, quarter oder year sein")
    if not isinstance(date_from, date) or not isinstance(date_to, date) or not date_from < date_to:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Anfangsstichtag muss vor dem Endstichtag liegen")
    account_ids = tuple(dict.fromkeys(account_ids))
    connection = store.connect()
    try:
        stamp = _cache_stamp(connection)
        revision = stamp[0]
        accounts = {row[0] for row in connection.execute("SELECT account_id FROM accounts")}
        missing = [account_id for account_id in account_ids if account_id not in accounts]
        if missing:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {missing[0]}")
        # Einzelbeträge je Zeitraum/Konten/Datenstand einmal ermitteln; Art, Raster und netto werden daraus abgeleitet.
        cache_key = ("payments", date_from, date_to, tuple(sorted(account_ids)), currency, stamp)
        cached = _cache_get(store, cache_key)
        if cached is None:
            builder = _Builder(store, connection, date_from, date_to, set(account_ids) if account_ids else accounts,
                               not account_ids, currency, payments_only=True)
            builder._process_events()
            cached = (tuple(builder.entries), dict(builder.income_info))
            if _cache_stamp(connection) == stamp:
                _cache_put(store, cache_key, cached)
    finally:
        connection.close()
    raw_entries, income_info = cached
    periods = _period_keys(date_from, date_to, granularity)
    cells: dict[tuple, dict[str, _Sum]] = {}
    totals = {key: _Sum() for key in periods}
    grand = _Sum()
    entries = []
    wanted_type = _INCOME_TYPE_BY_MODE.get(mode)
    for category, key, value, event_id, day, incomplete in raw_entries:
        if category != PAYMENT_MODES[mode] or day is None:
            continue
        kind = income_info[event_id][0] if category == "earnings" else None
        if wanted_type is not None and kind != wanted_type:
            continue
        if net:
            value, incomplete = income_info[event_id][1], False  # Gutschrift ist auch ohne Steuerbeleg bekannt
        if value is not None and value == ZERO and not incomplete:
            continue
        period = _period_key(day, granularity)
        if period not in totals:
            continue
        cells.setdefault(key, {}).setdefault(period, _Sum()).add(value, event_id, incomplete=incomplete)
        totals[period].add(value, event_id, incomplete=incomplete)
        grand.add(value, event_id, incomplete=incomplete)
        entries.append(PaymentEntry(event_id, day, key[0], key[1], key[2], value,
                                    "unknown" if value is None else ("incomplete" if incomplete else "complete"), kind))
    rows = []
    for key, by_period in cells.items():
        row_total = _Sum()
        for part in by_period.values():
            row_total.add(part.amount, incomplete=part.completeness == "incomplete")
        rows.append(PaymentRow(key[0], key[1], key[2], tuple(by_period[period].amount if period in by_period else ZERO
                                                              for period in periods),
                               tuple(by_period[period].completeness if period in by_period else "complete" for period in periods),
                               row_total.amount, row_total.completeness))
    running = _Sum()
    cumulative, cumulative_completeness = [], []
    for period in periods:
        part = totals[period]
        if part.known or part.unknown:
            running.add(part.amount, incomplete=part.completeness == "incomplete")
        cumulative.append(running.amount if running.known or running.unknown else ZERO)
        cumulative_completeness.append(running.completeness)
    return PaymentsReport(date_from, date_to, mode, granularity, currency, tuple(sorted(account_ids)), revision, periods,
                          tuple(rows), tuple(totals[period].amount if totals[period].known or totals[period].unknown else ZERO
                                             for period in periods),
                          tuple(totals[period].completeness for period in periods), grand.amount if grand.known or grand.unknown else ZERO,
                          grand.completeness, tuple(sorted(entries, key=lambda item: (item.date, item.event_id), reverse=True)),
                          net, tuple(cumulative), tuple(cumulative_completeness))


# --- Monatsrendite (Nutzerentscheidung 9. Dezember 2026, Reiter Rendite) ------------------------------------------------
# Kurs höchstens so viele Tage vor dem Monatsende (Wochenende, Feiertage); sonst gilt das Wertpapier im Monat als nicht
# bewertet (kein fortgeschriebener Kurs in der Rendite).
RETURN_PRICE_MAX_AGE_DAYS = 7
# Teilbestand nur, wenn die bewerteten Wertpapiere mindestens diesen Anteil des Kapitals tragen (Kapital der übrigen
# mit ihrem letzten bekannten, ggf. älteren Wert geschätzt – nur für diese Schwelle, nie für die Rendite selbst).
RETURN_MIN_COVERAGE = RationalAmount(1, 2)


def _month_end(year: int, month: int) -> date:
    return (date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)) - timedelta(days=1)


# Monatsend-Bestände aller Depots je Datenstand (21.12.2026): Die Vorberechnung rechnet die Monatsrendite für „alle
# Depots“ und jedes Depot einzeln über dieselben Stichtage; die Positionen eines Depots sind genau der Ausschnitt aus
# dem Abruf aller Depots. Je Store nur der jüngste Datenstand.
_HOLDINGS_CACHE: "WeakKeyDictionary[object, tuple]" = WeakKeyDictionary()


def _month_end_holdings(store, depot_ids, days, stamp=None, all_depot_ids=None) -> dict:
    """Stückbestände (ohne Kosten und Marktdaten) je Stichtag; Leselast der Monatsrendite beim ersten Aufruf.

    Repariert einen eventuell veralteten Bestandsindex einmal vor den parallelen, rein lesenden Abrufen. Jeder Abruf
    nutzt danach eine eigene Verbindung und überspringt nur diese bereits erledigte Prüfung. Mit ``stamp`` und
    ``all_depot_ids`` werden die Bestände aller Depots gelesen, je Datenstand gemerkt und auf ``depot_ids`` gefiltert."""
    if not days:
        return {}
    shared = stamp is not None and all_depot_ids is not None and set(depot_ids) <= set(all_depot_ids)
    read_ids = tuple(all_depot_ids) if shared else tuple(depot_ids)

    def read(day):
        return store.get_depot_holdings(day, read_ids, include_history=False, include_costs=False,
                                        include_market_data=False, repair_index=False, include_evidence=False).items
    known: dict = {}
    if shared:
        with _CACHE_LOCK:
            entry = _HOLDINGS_CACHE.get(store)
            if entry is not None and entry[0] == (stamp, read_ids):
                known = entry[1]
    missing = [day for day in days if day not in known]
    if missing:
        store.repair_stale_balance_index()
        with ThreadPoolExecutor(max_workers=4) as pool:
            fresh = dict(zip(missing, pool.map(read, missing)))
        if shared:
            with _CACHE_LOCK:
                entry = _HOLDINGS_CACHE.get(store)
                merged = dict(entry[1]) if entry is not None and entry[0] == (stamp, read_ids) else {}
                merged.update(fresh)
                _HOLDINGS_CACHE[store] = ((stamp, read_ids), merged)
        known = {**known, **fresh}
    if not shared or set(depot_ids) == set(read_ids):
        return {day: known[day] for day in days}
    wanted = set(depot_ids)
    return {day: tuple(item for item in known[day] if item.account_id in wanted) for day in days}


def _return_boundaries(first_day: date, date_to: date) -> list[date]:
    """Monatsenden vom Monat vor dem ersten Bestand bis vor ``date_to``, dann ``date_to`` (laufender Monat bis heute)."""
    year, month = (first_day.year, first_day.month - 1) if first_day.month > 1 else (first_day.year - 1, 12)
    days = [_month_end(year, month)]
    while True:
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
        end = _month_end(year, month)
        if end >= date_to:
            break
        days.append(end)
    if days[-1] < date_to:
        days.append(date_to)
    return days


def _weight(start: date, end: date, day: date | None) -> RationalAmount:
    """Modified Dietz: Anteil des Zeitraums, den eine Bewegung am Tag ``day`` im Kapital steht (unbekannter Tag: Mitte)."""
    span = (end - start).days
    if day is None:
        return RationalAmount(1, 2)
    return RationalAmount(max(0, min(span, (end - day).days)), span)


def _instrument_results(builder, bridge, start: date, end: date) -> dict[str, dict]:
    """Je Wertpapier: Anfangs-/Endwert, Erfolgsteile, Modified-Dietz-Kapital und ob es im Zeitraum bewertbar ist.

    Bewertbar (``ok``) = Kurs höchstens RETURN_PRICE_MAX_AGE_DAYS alt an beiden Stichtagen, vollständige Kategorien,
    alle Bewegungen bewertet und stimmiger Mengenabgleich (Anfangsstücke + Zu-/Abgänge = Endstücke)."""

    def weight(day: date | None) -> RationalAmount:
        return _weight(start, end, day)

    values: dict[str, list] = {}
    quantities: dict[str, list] = {}
    known: dict[str, list] = {}
    fresh: dict[str, bool] = {}
    for lines, day, index in ((bridge.start_lines, start, 0), (bridge.end_lines, end, 1)):
        for line in lines:
            if line.instrument_id is None:
                continue
            slot = values.setdefault(line.instrument_id, [ZERO, ZERO])
            # Ein am Stichtag ausdrücklich ausgewiesener Reportwert ist auch ohne separaten Stückkurs gültig.
            ok = (line.value is not None and (line.status == "reported" or
                  (line.price_date is not None and (day - line.price_date).days <= RETURN_PRICE_MAX_AGE_DAYS)))
            fresh[line.instrument_id] = fresh.get(line.instrument_id, True) and ok
            slot[index] = slot[index] + line.value if line.value is not None else slot[index]
            counts = quantities.setdefault(line.instrument_id, [ZERO, ZERO])
            counts[index] = counts[index] + line.quantity if line.quantity is not None and counts[index] is not None else None
            if line.value is None:
                known.setdefault(line.instrument_id, [True, True])[index] = False
    ops: dict[str, list] = {}
    moved_quantity: dict[str, RationalAmount | None] = {}
    for day, _event_id, operation, instrument, quantity, value in builder.fifo_ops:
        ops.setdefault(instrument, []).append((day, operation, value))
        before = moved_quantity.get(instrument, ZERO)
        moved_quantity[instrument] = (None if before is None or quantity is None
                                      else before + (quantity if operation in ("buy", "split") else ZERO - quantity))
    # Rendite je Wertpapier (V10-399): die einzelnen Bewegungen (Vorgang, Tag, Art, Stück, Wert) zu denselben Ergebnissen.
    events: dict[str, list] = {}
    for day, event_id, operation, instrument, quantity, value in builder.fifo_ops:
        events.setdefault(instrument, []).append((event_id, day, operation, quantity, value))
    entries: dict[object, list] = {}
    for category, key, value, event_id, day, _incomplete in builder.entries:
        if key[0] is not None:
            events.setdefault(key[0], []).append((event_id, day, category, None, value))
        if category == "earnings":
            entries.setdefault(key[0], []).append((day, value))
    instruments = set(values) | set(builder.flows) | set(ops) | {
        key[0] for sums in builder.categories.values() for key in sums if key[0] is not None}
    results: dict[str, dict] = {}
    for instrument in sorted(instruments):
        start_value, end_value = values.get(instrument, (ZERO, ZERO))
        ok = fresh.get(instrument, True)
        problem = None if ok else "price"
        parts = {}
        for name in ("capital_gains", "realized_capital_gains", "earnings", "fees", "taxes"):
            part = builder.categories[name].get((instrument, None, None))
            if part is not None and part.completeness != "complete":
                ok, problem = False, problem or "category"
            parts[name] = part.amount if part is not None and part.amount is not None else ZERO
        # Mengenabgleich: Anfangsstücke + Zu-/Abgänge = Endstücke; sonst fehlt eine Bewegung (z. B. gebuchte Stücke vor
        # dem ersten Report ohne Anfangsbestand) und der Monat würde einen Scheinerfolg zeigen.
        start_count, end_count = quantities.get(instrument, (ZERO, ZERO))
        delta = moved_quantity.get(instrument, ZERO)
        if start_count is None or end_count is None or delta is None or start_count + delta != end_count:
            ok, problem = False, problem or "quantity"
        capital = start_value
        for day, operation, value in ops.get(instrument, ()):
            if operation == "split":
                continue  # reiner Split: kein Kapitalfluss, die Stücke zählt der Mengenabgleich
            if value is None or operation not in ("buy", "sell"):
                ok, problem = False, problem or "movement"
                continue
            capital = capital + (value if operation == "buy" else ZERO - value) * weight(day)
        for day, value in entries.get(instrument, ()):
            if value is None:
                ok, problem = False, problem or "movement"
                continue
            capital = capital - value * weight(day)
        moved = start_value != ZERO or end_value != ZERO or ops.get(instrument) or any(parts.values())
        if not moved:
            continue
        results[instrument] = {"start_value": start_value, "end_value": end_value, "parts": parts, "capital": capital,
                               "flows": [(day, value if operation == "buy" else ZERO - value) for day, operation, value
                                         in ops.get(instrument, ()) if value is not None and operation in ("buy", "sell")],
                               "ok": ok, "known": known.get(instrument, [True, True]), "problem": problem,
                               "units": (start_count, end_count), "events": events.get(instrument, [])}
    _merge_capital_exchanges(builder, results, fresh, quantities, entries, weight)
    # Bezugsrechte ohne Kurs: bleiben ausgeschlossen, zählen aber nicht als unbekannter Anteil des Monats. Gilt nur für
    # Papiere, deren sämtliche Stückbewegungen Zuteilung oder Verfall von Bezugsrechten sind.
    rights = {instrument for instrument in results if instrument in ops and all(
        event_id in builder.rights_event_ids for _day, event_id, _op, op_instrument, _q, _v in builder.fifo_ops
        if op_instrument == instrument)}
    for instrument in rights:
        result = results[instrument]
        if not result["ok"]:
            result.update(start_value=ZERO, end_value=ZERO, known=[True, True])
    return results


def _merge_capital_exchanges(builder, results, fresh, quantities, entries, weight) -> None:
    """Umtausch, Fusion und Abspaltung ohne Geld (Nutzerentscheidung 20.12.2026): Die beteiligten Wertpapiere gehen
    wertneutral ineinander über. Sie zählen im Monat als eine Einheit aus Anfangswert (alte Papiere) und Endwert (neue),
    wenn alle beteiligten Papiere an beiden Stichtagen frisch bewertet sind, die Stücke aufgehen und alle übrigen
    Bewegungen bewertet sind. Erfolg = Endwert − Anfangswert − Netto-Käufe + Erträge − Gebühren − Steuern; sonst bleibt
    es bei der Einzelbetrachtung (nicht bewertbar)."""
    exchanges = {event_id: moves for event_id, moves in builder.capital_exchanges.items()
                 if any(instrument in results for instrument, _quantity in moves)}
    if not exchanges:
        return
    group_of: dict[str, set[str]] = {}
    for moves in exchanges.values():
        members = set().union(*(group_of.get(instrument, {instrument}) for instrument, _quantity in moves))
        for instrument in members:
            group_of[instrument] = members
    moved: dict[str, RationalAmount | None] = {}
    for moves in exchanges.values():
        for instrument, quantity in moves:
            before = moved.get(instrument, ZERO)
            moved[instrument] = None if before is None or quantity is None else before + quantity
    seen: set[int] = set()
    for members in group_of.values():
        if id(members) in seen:
            continue
        seen.add(id(members))
        start_value = end_value = capital = flows = ZERO
        moves_of_group: list[tuple] = []
        parts = dict.fromkeys(("earnings", "fees", "taxes"), ZERO)
        valid = True
        for instrument in members:
            result = results.get(instrument)
            if result is None or not fresh.get(instrument, False) or not all(result["known"]):
                valid = False
                break
            if any((part := builder.categories[name].get((instrument, None, None))) is not None
                   and part.completeness != "complete" for name in parts):
                valid = False
                break
            delta = moved.get(instrument, ZERO)
            for day, event_id, operation, op_instrument, quantity, value in builder.fifo_ops:
                if op_instrument != instrument or event_id in exchanges:
                    continue  # die Kapitalmaßnahme selbst: wertneutral, Stücke über ``moved``
                if quantity is None or delta is None or operation not in ("buy", "sell", "split"):
                    valid = False
                    break
                delta = delta + (quantity if operation in ("buy", "split") else ZERO - quantity)
                if operation == "split":
                    continue
                if value is None:
                    valid = False
                    break
                signed = value if operation == "buy" else ZERO - value
                flows = flows + signed
                moves_of_group.append((day, signed))
                capital = capital + signed * weight(day)
            start_count, end_count = quantities.get(instrument, (ZERO, ZERO))
            if not valid or start_count is None or end_count is None or start_count + delta != end_count:
                valid = False
                break
            for day, value in entries.get(instrument, ()):
                if value is None:
                    valid = False
                    break
                capital = capital - value * weight(day)
            if not valid:
                break
            for name in parts:
                parts[name] = parts[name] + result["parts"][name]
            start_value = start_value + result["start_value"]
            end_value = end_value + result["end_value"]
        if not valid:
            # Nicht bewertbar: Die Gruppe bleibt ausgeschlossen, ihr Gewicht ist der Anfangswert der alten Papiere. Neue
            # Papiere ohne Endkurs machen den Anteil dann nicht mehr unbestimmt (sonst wäre der ganze Monat unbekannt).
            group = [results.get(instrument) for instrument in members]
            if all(result is not None for result in group) and all(
                    result["known"][0] for result in group) and any(result["start_value"] != ZERO for result in group):
                for result in group:
                    if result["start_value"] == ZERO:
                        result["known"] = [True, True]
            continue
        group_events = [event for instrument in sorted(members) for event in results[instrument]["events"]
                        if event[0] not in exchanges]
        for instrument in members:
            del results[instrument]
        parts = {"capital_gains": end_value - start_value - flows, "realized_capital_gains": ZERO, **parts}
        results["|".join(sorted(members))] = {"start_value": start_value, "end_value": end_value, "parts": parts,
                                              "capital": start_value + capital, "flows": moves_of_group, "ok": True, "known": [True, True],
                                              "problem": None, "units": (None, None), "events": group_events}


def _instrument_months(results: dict[str, dict], period_start: date, end: date) -> tuple[InstrumentMonth, ...]:
    """Monatsergebnisse je Wertpapier in der Form der Anwendungsschicht (Rendite je Wertpapier, V10-399)."""
    months = []
    for key, result in results.items():
        parts = result["parts"]
        events = tuple(InstrumentEvent(day, kind, quantity, value) for _event, day, kind, quantity, value in result["events"])
        usable = result["ok"] and all(event.value is not None or event.kind == "split" for event in events)
        months.append(InstrumentMonth(
            tuple(key.split("|")), period_start, end, result["start_value"], result["end_value"], *result["units"],
            parts["capital_gains"] + parts["realized_capital_gains"], parts["earnings"], parts["fees"], parts["taxes"],
            None if usable else result["problem"] or "movement", events if usable else ()))
    return tuple(months)


def _peak_capital(start_value: RationalAmount, flows) -> RationalAmount:
    """Höchstes eingesetztes Kapital: Anfangswert und Netto-Zuflüsse, taggenau fortgeschrieben."""
    by_day: dict[date, RationalAmount] = {}
    for day, amount in flows:
        by_day[day] = by_day.get(day, ZERO) + amount
    running = peak = start_value
    for day in sorted(by_day):
        running = running + by_day[day]
        if peak < running:
            peak = running
    return peak


def _month_return(builder, bridge, start: date, end: date, results: dict[str, dict] | None = None) -> PeriodReturn:
    """Modified Dietz über die bewertbaren Wertpapiere eines Monats (Brückenregeln für Erfolg und Bewegungen)."""

    def weight(day: date | None) -> RationalAmount:
        return _weight(start, end, day)

    gain_total = capital_total = excluded_capital = start_total = ZERO
    flows: list[tuple] = []
    income_and_realized = ZERO
    coverage_known = True
    covered, excluded = 0, []
    if results is None:
        results = _instrument_results(builder, bridge, start, end)
    for instrument, result in results.items():
        start_value, end_value, parts, capital = (result["start_value"], result["end_value"], result["parts"],
                                                  result["capital"])
        if not result["ok"]:
            excluded.append(instrument)
            flags = result["known"]
            if flags[0] and start_value != ZERO:
                excluded_capital = excluded_capital + (start_value if ZERO < start_value else ZERO - start_value)
            elif flags[1] and end_value != ZERO:
                excluded_capital = excluded_capital + (end_value if ZERO < end_value else ZERO - end_value)
            elif flags[0] and start_value == ZERO and ZERO < capital:
                # Im Monat neu gekauft, Endwert unbekannt (z. B. kein Wechselkurs): Gewicht = bewertete Käufe (20.12.2026)
                excluded_capital = excluded_capital + capital
            elif start_value != ZERO or end_value != ZERO or not (flags[0] and flags[1]):
                coverage_known = False
            continue
        covered += 1
        gain_total = (gain_total + parts["capital_gains"] + parts["realized_capital_gains"] + parts["earnings"]
                      - parts["fees"] - parts["taxes"])
        income_and_realized = income_and_realized + parts["realized_capital_gains"] + parts["earnings"]
        capital_total = capital_total + capital
        start_total = start_total + start_value
        flows.extend(result["flows"])
    # V10-473: War das Geld nur einen kleinen Teil des Monats angelegt (Kauf kurz vor Monatsende, Verkauf kurz nach
    # Monatsanfang), wird das zeitgewichtete Kapital winzig und die Rendite beliebig groß, auch unter −100 %. Liegt es unter
    # der Hälfte des höchsten eingesetzten Kapitals, gilt der Erfolg auf dieses Kapital.
    # V10-497: Nur wenn anfangs kaum etwas angelegt war oder fast alles abfloss. Trägt der Anfangswert den Monat, ist das
    # zeitgewichtete Kapital richtig; ein großer Zukauf am Monatsende drückte die Rendite sonst gegen null.
    peak = _peak_capital(start_total, flows)
    carried = not start_total * RationalAmount(10) < peak and not capital_total * RationalAmount(2) < start_total
    time_weighted = carried or not capital_total * RationalAmount(2) < peak
    if not time_weighted:
        capital_total = peak
    # Erträge, Gebühren und Steuern ohne einzelnes Wertpapier (z. B. Depotentgelt): Teil des Erfolgs, bezahlt von außen.
    loose_complete = True
    loose = False
    for name, sign in (("earnings", 1), ("fees", -1), ("taxes", -1)):
        for key, part in builder.categories[name].items():
            if key[0] is not None:
                continue
            loose = True
            if part.completeness != "complete" or part.amount is None:
                loose_complete = False
                continue
            gain_total = gain_total + part.amount if sign > 0 else gain_total - part.amount
            if name == "earnings":
                income_and_realized = income_and_realized + part.amount
    for category, key, value, _event_id, day, _incomplete in builder.entries:
        if key[0] is None and value is not None and time_weighted:
            capital_total = capital_total + (ZERO - value if category == "earnings" else value) * weight(day)
    holding_count = covered + len(excluded)
    if not holding_count and not loose:
        return PeriodReturn(start, end, None, "empty")
    coverage = (capital_total / (capital_total + excluded_capital)
                if coverage_known and ZERO < capital_total else None)
    if not covered or not ZERO < capital_total or (excluded and (coverage is None or coverage < RETURN_MIN_COVERAGE)):
        return PeriodReturn(start, end, None, "unknown", None, None, covered, holding_count, tuple(excluded), coverage)
    if gain_total < ZERO - capital_total:
        return PeriodReturn(start, end, None, "unknown", None, None, covered, holding_count, tuple(excluded), coverage)
    status = "complete" if not excluded and loose_complete else "partial"
    return PeriodReturn(start, end, gain_total / capital_total, status, gain_total, capital_total, covered, holding_count,
                        tuple(excluded), coverage, gain_total - income_and_realized)


def _split_day(results: dict[str, dict], start: date, end: date) -> date | None:
    """V10-497: Tag, an dem ein Monat mit einer im Verhältnis großen Bewegung geteilt wird: vor dem Zufluss, nach dem Abfluss."""
    usable = [result for result in results.values() if result["ok"]]
    start_total = sum((result["start_value"] for result in usable), ZERO)
    capital = sum((result["capital"] for result in usable), ZERO)
    flows = [flow for result in usable for flow in result["flows"]]
    if not capital * RationalAmount(2) < _peak_capital(start_total, flows):
        return None
    by_day: dict[date, RationalAmount] = {}
    for day, amount in flows:
        by_day[day] = by_day.get(day, ZERO) + amount
    moved = [(amount if ZERO < amount else ZERO - amount, day, ZERO < amount) for day, amount in by_day.items() if amount != ZERO]
    if start_total == ZERO and len(moved) < 2:
        return None  # ein einziger Kauf: sein Kapital ist schon das höchste eingesetzte
    for _amount, day, inflow in sorted(moved, key=lambda item: (item[0], item[1]), reverse=True):
        split = day - timedelta(days=1) if inflow else day
        if start < split < end:
            return split
    return None


def _joined_month(month: PeriodReturn, parts: tuple[PeriodReturn, ...]) -> PeriodReturn:
    """Verkettete Teilrenditen eines Monats; ohne belegte Zwischenbewertung bleibt die ungeteilte Rechnung."""
    used = [part for part in parts if part.status != "empty"]
    if (not used or any(part.status == "unknown" or not set(part.excluded_instrument_ids) <= set(month.excluded_instrument_ids) for part in used)
            or (month.status == "complete" and any(part.status != "complete" for part in used))):
        return month
    ratio = price = RationalAmount(1)
    days, weighted = 0, ZERO
    for part in used:
        ratio = ratio * (RationalAmount(1) + part.ratio)
        price = price * (RationalAmount(1) + (part.ratio_without_income if part.ratio_without_income is not None
                                              else part.gain_without_income / part.capital))
        span = (part.period_end - part.period_start).days
        days, weighted = days + span, weighted + part.capital * RationalAmount(span)
    return replace(month, ratio=ratio - RationalAmount(1), ratio_without_income=price - RationalAmount(1),
                   capital=weighted / RationalAmount(days))


def _capital_month(builder, bridge, period_start: date, end: date) -> tuple[CapitalMonth, dict]:
    """Depotwert am Monatsende (Wertpapiere, Brückenbewertung) und Kapitalbewegungen des Monats (Variante A).

    Zweiter Wert: Summen der bewerteten Bewegungen je Art (für das kumulierte investierte Kapital)."""
    def total(lines):
        value = ZERO
        for line in lines:
            if line.instrument_id is None:
                continue
            if line.value is None:
                if line.quantity != ZERO:
                    return None
            else:
                value = value + line.value
        return value

    value, value_start = total(bridge.end_lines), total(bridge.start_lines)
    sums: dict[str, RationalAmount] = {"buys": ZERO, "sells": ZERO, "transfers_in": ZERO, "transfers_out": ZERO}
    unvalued: dict[str, int] = dict.fromkeys(sums, 0)
    for _day, event_id, operation, instrument, _quantity, amount in builder.fifo_ops:
        if event_id in builder.capital_action_ids:
            continue  # Kapitalmaßnahme: kein Zu- oder Abfluss (Barausgleich bleibt Geldkonto)
        if (event_id, instrument) in builder.buy_delivery_ids:
            continue  # Stücke zu bereits gezählten Barkäufen: kein zweiter Zufluss
        transfer = event_id in builder.transfer_event_ids
        if operation == "sell":
            key = "transfers_out" if transfer else "sells"
        else:  # Kauf/Einlieferung; Vorgang ohne Stückzahl oder Wert zählt als nicht bewerteter Zugang
            key = "transfers_in" if transfer or operation != "buy" else "buys"
        if amount is None or operation not in ("buy", "sell"):
            unvalued[key] += 1
        else:
            sums[key] = sums[key] + amount
    values = {key: None if unvalued[key] else sums[key] for key in sums}
    return (CapitalMonth(period_start, end, value, values["buys"], values["sells"], values["transfers_in"],
                         values["transfers_out"], None, sum(unvalued.values()), value_start), sums)


def _holdings_value(store, stamp, day, depot_ids, currency, fallback) -> RationalAmount | None:
    """Summe der Kurswerte wie im Depotbestand; ist eine Position dort nicht bewertet, bleibt ``fallback``."""
    items = [item for item in _valued_holdings(store, stamp, day, depot_ids) if item.current_quantity != ZERO]
    quotes = _quotes(items)
    if len(quotes) != len(items):
        return fallback
    connection = store.connect()
    try:
        rates = _RateBook(connection)
        values = [rates.convert(quote.market_value, quote.currency, currency, day) for quote in quotes.values()]
    finally:
        connection.close()
    return fallback if any(value is None for value in values) else sum(values, ZERO)


def _chain(months: list[PeriodReturn], start: date, end: date) -> PeriodReturn:
    """Verkettet Monate: (1 + r1)(1 + r2)… − 1; ein unbekannter Monat macht den Zeitraum unbekannt."""
    used = [month for month in months if month.status != "empty"]
    if not used:
        return PeriodReturn(start, end, None, "empty")
    if any(month.status == "unknown" for month in used):
        return PeriodReturn(start, end, None, "unknown", None, None, 0, max(month.holding_count for month in used))
    factor = RationalAmount(1)
    for month in used:
        factor = factor * (RationalAmount(1) + month.ratio)
    status = "partial" if any(month.status == "partial" for month in used) else "complete"
    excluded = tuple(dict.fromkeys(instrument for month in used for instrument in month.excluded_instrument_ids))
    gain = ZERO
    for month in used:
        gain = gain + month.gain
    return PeriodReturn(start, end, factor - RationalAmount(1), status, gain, None,
                        min(month.covered for month in used), max(month.holding_count for month in used), excluded)


def build_period_returns(store, date_to: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                         progress=None, *, date_from: date | None = None, collect: list | None = None) -> PortfolioReturns:
    """Monats-, Quartals- und Jahresrendite der Depots (leer = alle Depots) bis ``date_to``.

    Je Monat eine Brücke über die Depots; Bestände je Monatsende einmal gelesen (ohne Einstandsrechnung), Kurse und
    Wechselkurse über alle Monate gemeinsam. ``progress(erledigt, gesamt)`` meldet den Fortschritt. ``collect`` nimmt
    die Monatsergebnisse je Wertpapier auf (V10-399)."""
    if not isinstance(currency, str) or len(currency) != 3 or currency != currency.upper():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Berichtswährung muss ein dreistelliger Währungscode sein")
    connection = store.connect()
    try:
        stamp = _cache_stamp(connection)
        accounts = {row["account_id"]: row["kind"] for row in connection.execute("SELECT account_id,kind FROM accounts")}
    finally:
        connection.close()
    for account_id in account_ids:
        if account_id not in accounts:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {account_id}")
        if accounts[account_id] != "position":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Rendite nur für Depots")
    depot_ids = tuple(sorted(account_ids or (key for key, kind in accounts.items() if kind == "position")))
    if date_from is not None and (date_from > date_to or date_from == date.min):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiger Renditezeitraum")
    daily = date_from is not None and (date_to - date_from).days < 31
    cache_key = ("returns", date_to, depot_ids, currency, stamp, date_from)
    cached = _cache_get(store, cache_key) if collect is None else None
    if cached is not None:
        return cached
    spans = store.instrument_holding_spans(depot_ids) if depot_ids else {}
    if not spans:
        return PortfolioReturns(currency, depot_ids, stamp[0], (), (), ())
    if date_from is None:
        boundaries = _return_boundaries(min(first for first, _last in spans.values()), date_to)
    elif daily:
        boundaries = [date_from - timedelta(days=1) + timedelta(days=index)
                      for index in range((date_to - date_from).days + 2)]
    else:
        boundaries = _return_boundaries(date_from, date_to)
        boundaries[0] = date_from - timedelta(days=1)
    months: list[PeriodReturn] = []
    capital: list[CapitalMonth] = []
    capital_sums: list[dict] = []
    month_key = (depot_ids, currency, stamp, daily)
    with _CACHE_LOCK:
        entries = _MONTH_CACHE.get(store, {})
        known = dict(entries.get(month_key, {}))
        previous = None if known else max(
            ((key[2], value) for key, value in entries.items() if key[:2] == month_key[:2] and key[3:] == month_key[3:] and key[2][0] <= stamp[0]
             and key[2] != stamp), key=lambda pair: pair[0], default=None)
    if previous is not None:
        connection = store.connect()
        try:
            floor = _change_floor(connection, previous[0], stamp)
        finally:
            connection.close()
        if floor is not None:
            known = {bounds: entry for bounds, entry in previous[1].items() if bounds[1] < floor}
    computed: dict = {}
    total = len(boundaries) - 1
    all_depots = tuple(sorted(key for key, kind in accounts.items() if kind == "position"))

    def measured(start, end, depth):
        """Rendite eines Monatsteils aus eigener Brücke; Bestand und Kurse des Teilungstags wie an einem Monatsende."""
        event_ids = list(dict.fromkeys(event_id for event_id, _day in _events_between(store, connection, start, end)))
        builder = _Builder(store, connection, start, end, set(depot_ids), False, currency)
        builder.prices, builder.rates = prices, rates
        builder.forward_price_days = RETURN_PRICE_MAX_AGE_DAYS
        builder.preloaded_event_ids = event_ids
        at = _month_end_holdings(store, depot_ids, [start, end], stamp, all_depots)
        bridge = builder.build(stamp[0], depot_ids, (), depot_ids, at, {start: (), end: ()})
        results = _instrument_results(builder, bridge, start, end)
        return refined(_month_return(builder, bridge, start, end, results), results, start, end, depth)

    def refined(month, results, start, end, depth=3):
        split = _split_day(results, start, end) if depth and month.status in ("complete", "partial") else None
        if split is None:
            return month
        return _joined_month(month, (measured(start, split, depth - 1), measured(split, end, depth - 1)))

    connection = store.connect()
    try:
        prices, rates = _PriceBook(connection), _RateBook(connection)
        # Vorgänge aller noch zu rechnenden Monate in einer Abfrage statt je Monat (positions hat keinen Datumsindex
        # ohne Konto); Zuordnung zum Monat wie in _load_events: effective_date > Monatsanfang und <= Monatsende.
        ends = [day.isoformat() for day in boundaries[1:]]
        by_month: list[dict] = [{} for _ in range(total)]
        if any((boundaries[index], boundaries[index + 1]) not in known for index in range(total)):
            for event_id, day_text in _events_between(store, connection, boundaries[0], boundaries[-1]):
                by_month[bisect_left(ends, day_text)].setdefault(event_id, None)
        holdings = _month_end_holdings(store, depot_ids, sorted({day for index in range(total)
                                                                 if (boundaries[index], boundaries[index + 1]) not in known
                                                                 for day in (boundaries[index], boundaries[index + 1])}),
                                       stamp, all_depots)
        # Monatliche Brücken benötigen dieselben Ereignisfelder. Eine Jahresgruppe begrenzt den Speicherbedarf und
        # reduziert die wiederholten SQL-Abfragen von je Monat auf je Block; die Monatszuordnung bleibt unverändert.
        batch_size = 12
        for batch_start in range(0, total, batch_size):
            batch_end = min(total, batch_start + batch_size)
            missing_indices = [index for index in range(batch_start, batch_end)
                               if (boundaries[index], boundaries[index + 1]) not in known]
            event_bundle = None
            if missing_indices:
                batch_ids = tuple(dict.fromkeys(event_id for index in missing_indices for event_id in by_month[index]))
                if batch_ids:
                    loader = _Builder(store, connection, boundaries[batch_start], boundaries[batch_end],
                                      set(depot_ids), False, currency)
                    loaded = loader._load_events(batch_ids)
                    event_bundle = (loaded, loader.movement_types, loader.tax_confirmed, loader.net_reports)
            for index in range(batch_start, batch_end):
                start, end = boundaries[index], boundaries[index + 1]
                entry = known.get((start, end))
                if entry is None:
                    builder = _Builder(store, connection, start, end, set(depot_ids), False, currency)
                    builder.prices, builder.rates = prices, rates
                    builder.forward_price_days = 0 if daily else RETURN_PRICE_MAX_AGE_DAYS
                    builder.preloaded_event_ids = list(by_month[index])
                    builder.preloaded_event_bundle = event_bundle
                    bridge = builder.build(stamp[0], depot_ids, (), depot_ids, {start: holdings[start], end: holdings[end]},
                                           {start: (), end: ()})
                    period_start = start + timedelta(days=1)
                    results = _instrument_results(builder, bridge, start, end)
                    month = replace(refined(_month_return(builder, bridge, start, end, results), results, start, end),
                                    period_start=period_start)
                    month_capital, month_sums = _capital_month(builder, bridge, period_start, end)
                    entry = computed[(start, end)] = (
                        month, month_capital, dict(month_sums), _instrument_months(results, period_start, end))
                holdings.pop(start, None)
                months.append(entry[0])
                capital.append(entry[1])
                capital_sums.append(dict(entry[2]))
                if collect is not None:
                    collect.extend(entry[3])
                if progress is not None:
                    progress(index + 1, total)
        if _cache_stamp(connection) != stamp:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden während der Berechnung geändert")
    finally:
        connection.close()
    if computed or (previous is not None and known):
        with _CACHE_LOCK:
            entries = _MONTH_CACHE.setdefault(store, OrderedDict())
            # übernommene Monate gehören zum neuen Datenstand dazu, sonst rechnet die nächste Änderung sie neu
            entries.setdefault(month_key, {}).update({**known, **computed})
            entries.move_to_end(month_key)
            while len(entries) > _MONTH_CACHE_SIZE:
                entries.popitem(last=False)
    quarters, years = [], []
    for year in sorted({month.period_start.year for month in months}):
        in_year = [month for month in months if month.period_start.year == year]
        years.append(_chain(in_year, date(year, 1, 1), in_year[-1].period_end))
        for quarter in range(4):
            part = [month for month in in_year if (month.period_start.month - 1) // 3 == quarter]
            if part:
                quarters.append(_chain(part, date(year, quarter * 3 + 1, 1), part[-1].period_end))
    # Investiertes Kapital über die bewerteten Bewegungen; Bewegungen ohne Wert werden gezählt und gekennzeichnet.
    opening = capital[0].value_start if date_from is not None and capital else ZERO
    invested, missing = opening, 0
    for index, (month, builder_sums) in enumerate(zip(capital, capital_sums)):
        if invested is not None:
            invested = (invested + builder_sums["buys"] - builder_sums["sells"] + builder_sums["transfers_in"]
                        - builder_sums["transfers_out"])
        missing += month.unvalued_moves
        capital[index] = replace(month, invested=invested, unvalued_moves=missing)
    # Depotwert am Stichtag = Depotbestand (Nutzerentscheidung 29.12.2026). Die Monatsrenditen behalten an Anfang und Ende
    # jedes Monats dieselbe Kursregel, sonst entstünde aus dem Regelwechsel ein scheinbarer Gewinn.
    if capital:
        capital[-1] = replace(capital[-1], value_end=_holdings_value(store, stamp, date_to, depot_ids, currency, capital[-1].value_end))
    result = PortfolioReturns(currency, depot_ids, stamp[0], tuple(months), tuple(quarters), tuple(years),
                              tuple(capital), opening)
    _cache_put(store, cache_key, result)
    return result


def build_instrument_returns(store, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR") -> InstrumentReturns:
    """Rendite je Wertpapier seit dem ersten Kauf (V10-399) aus denselben Monaten wie ``build_period_returns``."""
    pieces: list[InstrumentMonth] = []
    returns = build_period_returns(store, as_of, account_ids, currency, collect=pieces)
    return InstrumentReturns(as_of, currency, returns.account_ids, returns.data_revision, instrument_returns(pieces, as_of))


FUND_ASSET_TYPES = frozenset({"etf", "fund", "fonds"})


def _period_start(as_of: date) -> date:
    """Monatsende vor dem Tag ein Jahr vorher (9.12.2026 → 30.11.2025): dort liegen Monatsendkurse aus dem Kursverlauf,
    an einem Tag mitten im Monat meist nur ein veralteter Kurs. Monatsende als Stichtag → Monatsende ein Jahr vorher."""
    if (as_of + timedelta(days=1)).day == 1:
        return _month_end(as_of.year - 1, as_of.month)
    first = date(as_of.year - 1, as_of.month, 1)
    return first - timedelta(days=1)


def build_fund_costs(store, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                     include_sold: bool = False) -> FundCosts:
    """ETF- und Fondsgebühren der letzten 12 Monate bis ``as_of`` über die Depots (leer = alle Depots).

    Durchschnittsposition je Monatsabschnitt aus Brückenwerten und tagesgewichteten Käufen/Verkäufen; Kurserfolg und
    Erträge aus einer Brücke über den ganzen Zeitraum (dieselben Prüfregeln wie die Monatsrendite)."""
    if not isinstance(as_of, date):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Stichtag fehlt")
    if not isinstance(currency, str) or len(currency) != 3 or currency != currency.upper():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Berichtswährung muss ein dreistelliger Währungscode sein")
    connection = store.connect()
    try:
        stamp = _cache_stamp(connection)
        accounts = {row["account_id"]: row["kind"] for row in connection.execute("SELECT account_id,kind FROM accounts")}
        masters = {row["instrument_id"]: (row["asset_type"], row["ter_percent_decimal"]) for row in connection.execute(
            "SELECT instrument_id,asset_type,ter_percent_decimal FROM instruments")}
    finally:
        connection.close()
    for account_id in account_ids:
        if account_id not in accounts:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {account_id}")
        if accounts[account_id] != "position":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Fondsgebühren nur für Depots")
    depot_ids = tuple(sorted(account_ids or (key for key, kind in accounts.items() if kind == "position")))
    cache_key = ("fund_costs", as_of, depot_ids, currency, include_sold, stamp)
    cached = _cache_get(store, cache_key)
    if cached is not None:
        return cached
    date_from = _period_start(as_of)

    def is_fund(instrument_id: str) -> bool:
        asset_type, ter = masters.get(instrument_id, ("", None))
        return (asset_type or "").lower() in FUND_ASSET_TYPES or ter is not None

    boundaries = [date_from]
    for month_end in _return_boundaries(date_from, as_of)[1:]:
        if date_from < month_end < as_of:
            boundaries.append(month_end)
    boundaries.append(as_of)
    total_days = (as_of - date_from).days
    average: dict[str, RationalAmount | None] = {}
    current: dict[str, RationalAmount | None] = {}
    connection = store.connect()
    try:
        prices, rates = _PriceBook(connection), _RateBook(connection)
        holdings: dict[date, tuple] = {}

        all_depots = tuple(sorted(key for key, kind in accounts.items() if kind == "position"))

        def bridge_for(start: date, end: date):
            for day in (start, end):
                if day not in holdings:
                    holdings[day] = _shared_holdings(store, stamp, day, depot_ids, all_depots, False)
            builder = _Builder(store, connection, start, end, set(depot_ids), False, currency)
            builder.prices, builder.rates = prices, rates
            builder.preloaded_event_ids, builder.preloaded_event_bundle = _shared_events(
                store, connection, stamp, start, end, currency)
            return builder, builder.build(stamp[0], depot_ids, (), depot_ids,
                                          {start: holdings[start], end: holdings[end]}, {start: (), end: ()})

        for start, end in zip(boundaries, boundaries[1:]):
            builder, bridge = bridge_for(start, end)
            values: dict[str, list] = {}
            for lines, index in ((bridge.start_lines, 0), (bridge.end_lines, 1)):
                for line in lines:
                    if line.instrument_id is None or not is_fund(line.instrument_id):
                        continue
                    slot = values.setdefault(line.instrument_id, [ZERO, ZERO])
                    if line.value is None and line.quantity != ZERO:
                        slot[index] = None
                    elif slot[index] is not None and line.value is not None:
                        slot[index] = slot[index] + line.value
            flows: dict[str, list] = {}
            for day, _event_id, operation, instrument, _quantity, value in builder.fifo_ops:
                if is_fund(instrument):
                    flows.setdefault(instrument, []).append((day, operation, value))
            for instrument in set(values) | set(flows):
                start_value, end_value = values.get(instrument, (ZERO, ZERO))
                segment = None
                if start_value is not None and end_value is not None:
                    weighted = net = ZERO
                    for day, operation, value in flows.get(instrument, ()):
                        if operation == "split":
                            continue
                        if value is None or operation not in ("buy", "sell"):
                            weighted = None
                            break
                        signed = value if operation == "buy" else ZERO - value
                        weighted, net = weighted + signed * _weight(start, end, day), net + signed
                    if weighted is not None:
                        # Wert im Abschnitt: Anfang + Bewegungen ab ihrem Tag + Kursänderung hälftig (linear).
                        segment = (start_value + weighted + (end_value - start_value - net) / RationalAmount(2)) \
                            * RationalAmount((end - start).days, total_days)
                before = average.get(instrument, ZERO)
                average[instrument] = None if before is None or segment is None else before + segment
                if end == as_of:
                    current[instrument] = end_value
        builder, bridge = bridge_for(date_from, as_of)
        results = _instrument_results(builder, bridge, date_from, as_of)
        if _cache_stamp(connection) != stamp:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden während der Berechnung geändert")
    finally:
        connection.close()
    lines, missing_ter = [], []
    total_cost = ZERO
    ter_base = ZERO
    for instrument in sorted(set(average) | {key for key in results if is_fund(key)}):
        result = results.get(instrument)
        now = current.get(instrument, ZERO)
        sold = now == ZERO
        if sold and not include_sold:
            continue
        mean = average.get(instrument)
        if mean is not None and mean == ZERO and result is None:
            continue
        gain = earnings = gain_ratio = earnings_ratio = None
        if result is not None and result["ok"]:
            parts = result["parts"]
            gain = parts["capital_gains"] + parts["realized_capital_gains"]
            earnings = parts["earnings"]
            if ZERO < result["capital"]:
                gain_ratio, earnings_ratio = gain / result["capital"], earnings / result["capital"]
        ter_text = masters.get(instrument, ("", None))[1]
        ter = ExactValue(ter_text) if ter_text is not None else None
        cost = None
        if ter is not None and mean is not None:
            cost = mean * _rational(ter_text) / RationalAmount(100)
            total_cost, ter_base = total_cost + cost, ter_base + mean
        elif ter is None:
            missing_ter.append(instrument)
        lines.append(FundCostLine(instrument, now, mean, gain, gain_ratio, earnings, earnings_ratio, ter, cost, sold))
    lines.sort(key=lambda line: (line.cost is None, ZERO - line.cost if line.cost is not None else ZERO,
                                 line.instrument_id))
    result_costs = FundCosts(as_of, date_from, currency, depot_ids, stamp[0], tuple(lines), total_cost,
                             total_cost / ter_base if ZERO < ter_base else None, tuple(missing_ter))
    _cache_put(store, cache_key, result_costs)
    return result_costs
