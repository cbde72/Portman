"""Selektive Gültigkeitsprüfung von Rechenständen anhand des dauerhaften Änderungsprotokolls.

Die globale Revision bleibt der Transaktionsschutz. Nur vollständig protokollierte, fachlich
eindeutig eingeordnete Änderungen dürfen die Übernahme eines älteren Rechenergebnisses erlauben.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from dataclasses import dataclass
from contextlib import contextmanager

# Diese Ergebnisse verwenden keine Marktpreise. Dividenden verwenden jedoch Wechselkurse.
_NO_MARKET_PRICE = frozenset({"buchungsanzahl", "steuerjahr", "steuern", "verrechnungslaeufe",
                              "verlusttopf-aktivitaet", "dividenden"})
_NO_EXCHANGE_RATE = _NO_MARKET_PRICE - {"dividenden"}
_TAX_RESULTS = frozenset({"steuerjahr", "steuern", "verrechnungslaeufe", "verlusttopf-aktivitaet", "vorabpauschale"})
_SCOPED_RESULTS = frozenset({"depotbestand", "bruecke", "renditen", "gewichtung", "performance-map",
                             "dashboard", "gebuehren", "dividenden", "wertpapier-renditen"})
_KNOWN_RESULTS = _SCOPED_RESULTS | _TAX_RESULTS | {"vermoegen-institut", "buchungsanzahl"}
_TAX_METADATA = frozenset({"tax_subject", "tax_institution_setting", "exemption_order", "tax_consumption",
                            "loss_pot_opening", "base_rate"})
_CASH_ONLY = frozenset({"manual_cash_booking"})
_PRICE_MARGIN = timedelta(days=8)  # Monatsrenditen können einen Kurs bis sieben Tage nach der Grenze verwenden.


@dataclass(frozen=True)
class Dependency:
    kind: str
    end: str | None = None
    accounts: tuple[str, ...] = ()
    currency: str | None = None
    tax_year: int | None = None
    subject: str | None = None

    def to_json(self) -> str:
        return json.dumps([self.kind, self.end, self.accounts, self.currency, self.tax_year, self.subject])

    @classmethod
    def from_json(cls, value: str | None):
        if not value:
            return None
        kind, end, accounts, currency, tax_year, subject = json.loads(value)
        return cls(kind, end, tuple(accounts), currency, tax_year, subject)


def dependency(kind: str, params: tuple) -> Dependency | None:
    if kind not in _KNOWN_RESULTS:
        return None
    if kind == "buchungsanzahl":
        return Dependency(kind)
    if kind in _TAX_RESULTS - {"vorabpauschale"}:
        return Dependency(kind, tax_year=params[0], subject=params[1] if len(params) > 1 and isinstance(params[1], str) else None)
    if kind == "bruecke":
        return Dependency(kind, params[1].isoformat(), tuple(params[2]), params[3])
    if kind in _SCOPED_RESULTS:
        return Dependency(kind, params[0].isoformat(), tuple(params[1]),
                          None if kind == "depotbestand" else params[2])
    return Dependency(kind, params[0].isoformat(), currency="EUR")


@dataclass(frozen=True)
class _Change:
    kind: str
    identity: str
    before: dict
    after: dict

    @property
    def states(self):
        return tuple(value for value in (self.before, self.after) if value)


class ResultDependencies:
    def __init__(self, store, stamp: str):
        self.store = store
        self.stamp = stamp
        self._windows = {}
        self._instruments = {}
        self._funds = None
        self._account_scope = {}
        self._market_currencies = {}

    @staticmethod
    def _parse_stamp(stamp: str):
        revision, count, last, version = stamp.split(":")
        return int(revision), int(count), last, version

    def _changes(self, old: str):
        if old in self._windows:
            return self._windows[old]
        result = self._load_changes(old)
        self._windows[old] = result
        return result

    def _load_changes(self, old: str):
        try:
            old_rev, old_count, old_last, old_code = self._parse_stamp(old)
            new_rev, new_count, new_last, new_code = self._parse_stamp(self.stamp)
        except (ValueError, AttributeError):
            return None
        if old_code != new_code or old_rev > new_rev:
            return None
        window = (old_rev, new_rev)
        with _connection(self.store) as con:
            rows = con.execute(
                "SELECT data_revision,entity_type,entity_id,before_json,after_json FROM manual_change_log "
                "WHERE data_revision>? AND data_revision<=? ORDER BY data_revision", window).fetchall()
            feed = con.execute(
                "SELECT data_revision,entity_type,entity_id,source_import_id FROM change_feed "
                "WHERE data_revision>? AND data_revision<=? ORDER BY data_revision", window).fetchall()
            if len({row[0] for row in rows if row[1] != "import_review_decision"} | {row[0] for row in feed}) != new_rev - old_rev:
                return None
            try:
                changes = [_Change(row[1], row[2], json.loads(row[3]) if row[3] else {},
                                   json.loads(row[4]) if row[4] else {}) for row in rows]
            except (ValueError, TypeError):
                return None
            imported = self._import_changes(con, feed)
            if imported is None:
                return None
            changes.extend(imported)
            changes = [change for change in changes if change.kind != "import_review_decision"]
            changes = [self._classify_instrument_change(change) for change in changes]
            if (old_count, old_last) != (new_count, new_last):
                # Nur nachvollziehbar hinzugekommene Klassifizierungen können nach ihrem Vorgang bewertet werden.
                old_rowid = int(old_last) if old_last != "None" else 0
                added = con.execute("SELECT COUNT(*) FROM position_cash_types WHERE rowid>?", (old_rowid,)).fetchone()[0]
                if new_count - old_count != added or added <= 0:
                    return None
                events = {row[0] for row in con.execute(
                    "SELECT DISTINCT p.event_id FROM position_cash_types t JOIN positions p ON p.position_id=t.position_id "
                    "WHERE t.rowid>?", (old_rowid,))}
                for event_id in events:
                    change = self._event_change(con, event_id)
                    if change is None:
                        return None
                    changes.append(change)
        allowed = _TAX_METADATA | _CASH_ONLY | {"market_price", "exchange_rate", "opening", "security_delivery", "transaction", "ter"}
        if any(change.kind not in allowed or not change.states
               or any(not isinstance(state, dict) for state in change.states) for change in changes):
            return None
        return changes

    @staticmethod
    def _classify_instrument_change(change: _Change) -> _Change:
        if change.kind != "instrument" or not change.before or not change.after:
            return change
        keys = set(change.before) | set(change.after)
        changed = {key for key in keys if change.before.get(key) != change.after.get(key)}
        if changed and changed <= {"revision", "ter_percent_decimal"} and "ter_percent_decimal" in changed:
            return _Change("ter", change.identity, change.before, change.after)
        return change

    @staticmethod
    def _event_change(con, event_id: str):
        # Auch Geldpositionen eines Wertpapierereignisses sowie seine belegten Depotzuordnungen berücksichtigen.
        event = con.execute("SELECT kind,booking_date,trade_date,value_date FROM events WHERE event_id=?", (event_id,)).fetchone()
        if event is None:
            return None
        if event[0] not in {"CASH_BOOKING", "BUY", "SELL", "DIVIDEND", "INTEREST", "REDEMPTION",
                            "opening_balance", "SECURITY_DELIVERY"}:
            return None
        rows = con.execute(
            "SELECT account_id,instrument_id FROM positions WHERE event_id=? UNION "
            "SELECT depot_account_id,instrument_id FROM event_instrument_attributions WHERE event_id=?",
            (event_id, event_id)).fetchall()
        if not rows:
            return None
        if event[0] in {"BUY", "SELL", "DIVIDEND", "REDEMPTION", "SECURITY_DELIVERY"} and not any(row[1] for row in rows):
            return None
        # Eine Zuordnung über mehrere Vorgänge kann weitere, hier nicht erfasste Depots betreffen.
        if con.execute("SELECT 1 FROM cash_flow_classifications WHERE event_id=? OR linked_event_id=? LIMIT 1",
                       (event_id, event_id)).fetchone():
            return None
        if con.execute("SELECT 1 FROM dividend_reversal_links WHERE cash_event_id=? OR original_event_id=? LIMIT 1",
                       (event_id, event_id)).fetchone():
            return None
        days = [value for value in event[1:] if value]
        days.extend(row[0] for row in con.execute("SELECT effective_date FROM positions WHERE event_id=?", (event_id,)) if row[0])
        return _Change("transaction", event_id, {}, {
            "accounts": sorted({row[0] for row in rows if row[0]}),
            "instruments": sorted({row[1] for row in rows if row[1]}),
            "effective_date": min(days) if days else None,
        })

    def _import_changes(self, con, feed):
        """Eindeutig neu angelegte Vorgänge ohne ergänzende Sonderberichte selektiv behandeln.

        Rücknahmen, Ergänzungen bestehender Ereignisse und weitere Importwirkungen benötigen den vollständigen
        Stand, solange der Änderungsfeed ihre alten Konto-/Instrumentzuordnungen nicht ausweist.
        """
        imports = {}
        for _revision, kind, identity, import_id in feed:
            if not import_id or kind not in {"import", "transaction"}:
                return None
            events = imports.setdefault(import_id, set())
            if kind == "transaction":
                events.add(identity)
        changes = []
        for import_id, event_ids in imports.items():
            status = con.execute("SELECT status FROM imports WHERE import_id=?", (import_id,)).fetchone()
            if status is None or status[0] != "committed" or not event_ids:
                return None
            if con.execute("SELECT 1 FROM import_contributions WHERE import_id=? AND target_type<>'event' LIMIT 1",
                           (import_id,)).fetchone():
                return None
            created = {row[0] for row in con.execute(
                "SELECT DISTINCT event_id FROM import_contributions WHERE import_id=? AND target_type='event' "
                "AND field_name='event' AND action='create'", (import_id,))}
            if created != event_ids:
                return None
            # Diese Tabellen haben zusätzliche, vom Ereignisfeed nicht vollständig beschriebene Wirkungen.
            for table in ("tax_consumption_sources", "cash_flow_classifications", "depot_report_snapshot_sources",
                          "dividend_reversal_links", "document_assignments", "report_section_balances",
                          "tax_year_states", "security_transfer_legs", "document_corporate_actions",
                          "loss_offset_statements", "cost_reports", "opening_entries",
                          "annual_tax_statements", "instrument_tax_notices"):
                if con.execute(f"SELECT 1 FROM {table} WHERE import_id=? LIMIT 1", (import_id,)).fetchone():
                    return None
            for event_id in sorted(event_ids):
                change = self._event_change(con, event_id)
                if change is None:
                    return None
                changes.append(change)
        return changes

    def _scope_instruments(self, accounts: tuple[str, ...]) -> set[str]:
        if accounts not in self._instruments:
            with _connection(self.store) as con:
                if accounts:
                    expanded = tuple(sorted(self._linked_accounts(accounts)))
                    marks = ",".join("?" for _ in expanded)
                    sql = (
                        f"SELECT instrument_id FROM balance_index WHERE account_id IN ({marks}) UNION "
                        f"SELECT instrument_id FROM depot_report_positions p JOIN depot_report_snapshots s "
                        f"ON s.report_id=p.report_id WHERE s.depot_account_id IN ({marks}) UNION "
                        f"SELECT instrument_id FROM positions WHERE event_id IN "
                        f"(SELECT event_id FROM positions WHERE account_id IN ({marks})) UNION "
                        f"SELECT instrument_id FROM event_instrument_attributions WHERE depot_account_id IN ({marks}) "
                        f"OR event_id IN (SELECT event_id FROM positions WHERE account_id IN ({marks}))"
                    )
                    rows = con.execute(sql, expanded * 5)
                else:
                    rows = con.execute("SELECT instrument_id FROM balance_index UNION SELECT instrument_id FROM positions "
                                       "UNION SELECT instrument_id FROM depot_report_positions "
                                       "UNION SELECT instrument_id FROM event_instrument_attributions")
                self._instruments[accounts] = {row[0] for row in rows if row[0]}
        return self._instruments[accounts]

    def _fund_instruments(self):
        if self._funds is None:
            with _connection(self.store) as con:
                self._funds = {row[0] for row in con.execute("SELECT instrument_id FROM instruments WHERE asset_type IN ('ETF','fund')")}
        return self._funds

    def _price_affects(self, dep: Dependency, change: _Change) -> bool:
        if dep.kind in _NO_MARKET_PRICE:
            return False
        for state in change.states:
            instrument = state.get("instrument_id")
            day = state.get("as_of")
            if not instrument or not day:
                return True
            if dep.end and date.fromisoformat(day) > date.fromisoformat(dep.end) + _PRICE_MARGIN:
                continue
            if dep.kind == "vorabpauschale" and instrument not in self._fund_instruments():
                continue
            if instrument in self._scope_instruments(dep.accounts):
                return True
        return False

    def _price_currencies(self, accounts: tuple[str, ...]) -> set[str]:
        if accounts not in self._market_currencies:
            instruments = self._scope_instruments(accounts)
            currencies = set()
            with _connection(self.store) as con:
                for instrument in instruments:
                    currencies.update(row[0] for row in con.execute(
                        "SELECT DISTINCT currency FROM market_prices WHERE instrument_id=?", (instrument,)) if row[0])
            self._market_currencies[accounts] = currencies
        return self._market_currencies[accounts]

    def _linked_accounts(self, accounts: tuple[str, ...]) -> set[str]:
        if accounts not in self._account_scope:
            scope = set(accounts)
            if accounts:
                marks = ",".join("?" for _ in accounts)
                with _connection(self.store) as con:
                    scope.update(row[0] for row in con.execute(
                        f"SELECT cash_account_id FROM depot_cash_account_links WHERE depot_account_id IN ({marks})", accounts))
            self._account_scope[accounts] = scope
        return self._account_scope[accounts]

    def _fx_affects(self, dep: Dependency, change: _Change) -> bool:
        if dep.kind in _NO_EXCHANGE_RATE:
            return False
        # Rendite-/Bestandsrechnungen können sowohl EUR als auch die gewählte Berichtswährung verwenden.
        # Solange die konkrete Fremdwährung einer Teilrechnung nicht sicher beschränkt ist, bleibt diese betroffen.
        for state in change.states:
            day = state.get("as_of")
            if not day:
                return True
            if dep.end and date.fromisoformat(day) > date.fromisoformat(dep.end) + _PRICE_MARGIN:
                continue
            pair = {state.get("base_currency"), state.get("quote_currency")}
            if None in pair:
                return True
            if pair.isdisjoint({"EUR", dep.currency}):
                continue  # Der Währungsrechner nutzt direkte Paare zur Berichts- bzw. EUR-Währung.
            if dep.kind in {"depotbestand", "gewichtung", "performance-map"}:
                # Der Depotbestand wandelt ausschließlich die API-Notierung mit EUR als Basis um.
                # Gewichtung und Performance-Map verwenden diesen bereits umgerechneten Bestand.
                if "EUR" not in pair or not ((pair - {"EUR"}) & self._price_currencies(dep.accounts)):
                    continue
            return True
        return False

    def _cash_affects(self, dep: Dependency, change: _Change) -> bool:
        if dep.kind in {"buchungsanzahl", "vermoegen-institut", "steuerjahr", "steuern", "dividenden"}:
            return True  # u.a. erste Buchung eines Steuerbezugs bzw. Beginn der Dividendenhistorie.
        if dep.kind in {"verrechnungslaeufe", "verlusttopf-aktivitaet", "vorabpauschale",
                        "depotbestand", "gewichtung", "performance-map", "renditen", "gebuehren", "dashboard",
                        "wertpapier-renditen"}:
            return False  # reine Geldbuchung ohne Zuordnung zu einem Wertpapier/Depot
        if dep.kind == "bruecke":
            return not dep.accounts or any(state.get("account_id") in dep.accounts for state in change.states)
        return True

    def _opening_affects(self, dep: Dependency, change: _Change) -> bool:
        if not all("account_id" in state and "instrument_id" in state for state in change.states):
            return True
        if all(not state["instrument_id"] for state in change.states):
            return self._cash_affects(dep, change)
        if dep.kind in _TAX_RESULTS or dep.kind in {"buchungsanzahl", "vermoegen-institut", "dividenden"}:
            return True
        # Eine Eröffnung ändert nur den jeweiligen Depotbestand, ihre Lots und die daraus berechneten Werte.
        return self._transaction_affects(dep, change)

    def _transaction_affects(self, dep: Dependency, change: _Change) -> bool:
        if dep.kind in _TAX_RESULTS or dep.kind in {"buchungsanzahl", "vermoegen-institut", "dividenden"}:
            return True
        if not dep.accounts:
            return True
        scope = self._linked_accounts(dep.accounts)
        instruments = self._scope_instruments(dep.accounts)
        for state in change.states:
            affected_accounts = set(state.get("accounts", ()))
            affected_accounts.update(value for value in (state.get("account_id"), state.get("destination_account_id")) if value)
            affected_instruments = set(state.get("instruments", ()))
            if state.get("instrument_id"):
                affected_instruments.add(state["instrument_id"])
            if not affected_accounts or affected_accounts & scope or affected_instruments & instruments:
                return True
        return False

    @staticmethod
    def _tax_affects(dep: Dependency, change: _Change) -> bool:
        if dep.kind not in _TAX_RESULTS:
            return False
        if change.kind == "base_rate":
            # Basiszins ist nur ein Eingabefaktor der Prognose, nicht der gebuchten Steuerbeträge.
            return dep.kind == "vorabpauschale" and any(
                not state.get("tax_year") or int(state["tax_year"]) == date.fromisoformat(dep.end).year
                for state in change.states)
        return True

    def _ter_affects(self, dep: Dependency, change: _Change) -> bool:
        if dep.kind in _TAX_RESULTS or dep.kind in {"buchungsanzahl", "dividenden", "gewichtung", "performance-map"}:
            return False
        return change.identity in self._scope_instruments(dep.accounts)

    @staticmethod
    def _after_stichtag(dep: Dependency, change: _Change) -> bool:
        """Später zugegangene Buchungen dürfen einen abgeschlossenen Zeitraum nicht unnötig entwerten."""
        if not dep.end or change.kind not in {"manual_cash_booking", "opening", "security_delivery", "transaction"}:
            return False
        end = date.fromisoformat(dep.end) + _PRICE_MARGIN
        for state in change.states:
            effective = state.get("effective_date")
            if not effective or date.fromisoformat(effective) <= end:
                return False
            if state.get("acquired_on") and date.fromisoformat(state["acquired_on"]) <= end:
                return False
        return True

    def can_reuse(self, dep: Dependency | None, old: str) -> bool:
        if old == self.stamp:
            return True
        if dep is None or dep.kind not in _KNOWN_RESULTS:
            return False
        changes = self._changes(old)
        if changes is None:
            return False
        try:
            for change in changes:
                if self._after_stichtag(dep, change):
                    continue
                if change.kind == "market_price" and self._price_affects(dep, change):
                    return False
                if change.kind == "exchange_rate" and self._fx_affects(dep, change):
                    return False
                if change.kind in _TAX_METADATA and self._tax_affects(dep, change):
                    return False
                if change.kind == "ter" and self._ter_affects(dep, change):
                    return False
                if change.kind in _CASH_ONLY and self._cash_affects(dep, change):
                    return False
                if change.kind == "opening" and self._opening_affects(dep, change):
                    return False
                if change.kind in {"security_delivery", "transaction"} and self._transaction_affects(dep, change):
                    return False
        except (ValueError, TypeError, KeyError, OverflowError):
            return False
        return True


@contextmanager
def _connection(store):
    connection = store.connect()
    try:
        yield connection
    finally:
        connection.close()
