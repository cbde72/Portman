"""Manuell nachgetragene Beträge von Käufen/Verkäufen ohne Geldbuchung (Nutzerauftrag 10. Dezember 2026).

Nur für Vorgänge der Arten BUY, SELL und REDEMPTION, die keine Geldposition auf einem Geldkonto haben (sonst gilt der
gebuchte Betrag). Der Beleg und die Buchung bleiben unverändert. Jede Anlage, Änderung, Löschung und jedes Rückgängig
steht im Änderungsprotokoll (manual_change_log, entity_type manual_trade_amount); Rückgängig stellt den Stand vor der
letzten protokollierten Änderung wieder her. Der Eintrag verschwindet mit dem Vorgang (ON DELETE CASCADE, wie 0050).
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from portman_v10.application.contracts import (ApplicationError, ErrorCode, ManualTradeAmount, ManualTradeAmountInput,
                                               PrintedTradeAmount)
from portman_v10.domain.values import ExactValue, canonical_decimal, compare_decimal_text

ENTITY = "manual_trade_amount"
TRADE_KINDS = ("BUY", "SELL", "REDEMPTION")
PURPOSE_FEE = "fee"  # 13.12.2026: Verkauf zur Begleichung von Depotgebühren (Migration 0069)
_CURRENCY = re.compile(r"[A-Z]{3}")


def _state(row) -> dict | None:
    if row is None:
        return None
    return {"amount": row["amount_decimal"], "currency": row["currency"], "note": row["note"], "purpose": row["purpose"]}


def _from_row(row) -> ManualTradeAmount:
    return ManualTradeAmount(row["event_id"], ExactValue(row["amount_decimal"]), row["currency"], row["note"],
                             row["revision"], row["data_revision"], row["updated_at"], row["purpose"])


def _check_revision(connection, expected: int) -> None:
    revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
    if revision != expected:
        raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte neu laden")


def _check_event(connection, event_id: str, purpose: str | None = None) -> None:
    event = connection.execute("SELECT kind FROM events WHERE event_id=?", (event_id,)).fetchone()
    if event is None:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
    if event["kind"] not in TRADE_KINDS:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Betrag nur für Käufe, Verkäufe und Rückzahlungen nachtragbar")
    if purpose == PURPOSE_FEE and event["kind"] == "BUY":
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gebührenzahlung nur bei Verkäufen und Rückzahlungen möglich")
    if connection.execute("SELECT 1 FROM positions p JOIN accounts a ON a.account_id=p.account_id "
                          "WHERE p.event_id=? AND a.kind='cash' LIMIT 1", (event_id,)).fetchone():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Vorgang hat bereits eine Geldbuchung; deren Betrag gilt")
    # 13.12.2026 (Nutzerbefund): Beleg mit Zahlungsbetrag 0 – der Erlös ging vollständig in belegte Gebühren/Steuern
    # (FNZ: VL-Entgelt, Verkauf wegen Vorabpauschale). Ein Nachtrag würde sie als Entnahme bzw. doppelt zählen.
    printed = unique_printed_settlement(connection.execute(
        "SELECT component_type,component_subtype,amount_decimal,currency FROM event_components WHERE event_id=?",
        (event_id,)).fetchall())
    if printed is not None and compare_decimal_text(printed[0], "0") == 0:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Beleg weist den Zahlungsbetrag 0,00 aus; Gebühren und Steuern "
                               "sind aus dem Beleg erfasst – nichts nachzutragen")


def _write(store, connection, event_id: str, state: dict | None, operation: str, extra: dict | None = None) -> int:
    """Setzt den Eintrag auf state (None = löschen), erhöht die Datenrevision und protokolliert vorher/nachher."""
    current = connection.execute("SELECT * FROM manual_trade_amounts WHERE event_id=?", (event_id,)).fetchone()
    before = _state(current)
    revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
    now = datetime.now().astimezone().isoformat()
    if state is None:
        connection.execute("DELETE FROM manual_trade_amounts WHERE event_id=?", (event_id,))
    elif current is None:
        connection.execute("INSERT INTO manual_trade_amounts(event_id,amount_decimal,currency,note,purpose,revision,"
                           "data_revision,updated_at) VALUES(?,?,?,?,?,1,?,?)",
                           (event_id, state["amount"], state["currency"], state["note"], state.get("purpose"), revision, now))
    else:
        connection.execute("UPDATE manual_trade_amounts SET amount_decimal=?,currency=?,note=?,purpose=?,revision=revision+1,"
                           "data_revision=?,updated_at=? WHERE event_id=?",
                           (state["amount"], state["currency"], state["note"], state.get("purpose"), revision, now, event_id))
    after = dict(state, **(extra or {})) if state is not None else None
    store._record_manual_change(connection, revision, ENTITY, event_id, operation, before, after)
    return revision


def list_manual_trade_amounts(store) -> tuple[ManualTradeAmount, ...]:
    connection = store.connect()
    try:
        return tuple(_from_row(row) for row in connection.execute("SELECT * FROM manual_trade_amounts ORDER BY event_id"))
    finally:
        connection.close()


def unique_printed_settlement(rows) -> tuple[str, str] | None:
    """Prüfbefunde 4/6 (12.12.2026): eine Regel für Trades-Reiter, Kapital/Rendite und Ertragsfenster – genau ein gedruckter
    Abrechnungsbetrag (trade_value/settlement_amount) → (Betrag ohne Vorzeichen, Währung); widersprüchlich, auch nur im
    Vorzeichen, oder fehlend → None (unbekannt)."""
    values = {(canonical_decimal(row["amount_decimal"]), row["currency"]) for row in rows
              if row["component_type"] == "trade_value" and row["component_subtype"] == "settlement_amount"
              and row["amount_decimal"] is not None and row["currency"]}
    if len(values) != 1:
        return None
    amount, currency = next(iter(values))
    return amount.lstrip("-"), currency


def list_printed_trade_amounts(store) -> tuple[PrintedTradeAmount, ...]:
    """12.12.2026: Käufe/Verkäufe ohne Geldbuchung mit genau einem gedruckten Abrechnungsbetrag (trade_value/
    settlement_amount); dieselbe Regel wie Kapital und Rendite (Performance-Brücke). Mehrdeutig → nicht geliefert."""
    connection = store.connect()
    try:
        found: dict[str, list] = {}
        for row in connection.execute(
                "SELECT c.event_id,c.component_type,c.component_subtype,c.amount_decimal,c.currency FROM event_components c "
                "JOIN events e ON e.event_id=c.event_id WHERE e.kind IN ('BUY','SELL','REDEMPTION') "
                "AND c.component_type='trade_value' AND c.component_subtype='settlement_amount' "
                # wie die Brücke: „ohne Geldbuchung“ heißt keine Position mit Währung
                "AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.currency IS NOT NULL)"):
            found.setdefault(row["event_id"], []).append(row)
        result = []
        for event_id, rows in sorted(found.items()):
            printed = unique_printed_settlement(rows)
            if printed is not None:
                result.append(PrintedTradeAmount(event_id, ExactValue(printed[0]), printed[1]))
        return tuple(result)
    finally:
        connection.close()


def save_manual_trade_amount(store, value: ManualTradeAmountInput) -> ManualTradeAmount:
    amount = canonical_decimal(value.amount.text)
    if compare_decimal_text(amount, "0") <= 0:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Betrag muss größer als 0 sein (ohne Vorzeichen)")
    currency = (value.currency or "").strip().upper()
    if not _CURRENCY.fullmatch(currency):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Währung als dreistelliger Code, z. B. EUR")
    note = (value.note or "").strip() or None
    purpose = value.purpose or None
    if purpose not in (None, PURPOSE_FEE):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Unbekannte Art des Nachtrags")
    with store.transaction() as connection:
        _check_revision(connection, value.expected_data_revision)
        _check_event(connection, value.event_id, purpose)
        current = connection.execute("SELECT * FROM manual_trade_amounts WHERE event_id=?", (value.event_id,)).fetchone()
        state = {"amount": amount, "currency": currency, "note": note, "purpose": purpose}
        if _state(current) != state:
            _write(store, connection, value.event_id, state, "create" if current is None else "update")
        row = connection.execute("SELECT * FROM manual_trade_amounts WHERE event_id=?", (value.event_id,)).fetchone()
        return _from_row(row)


def delete_manual_trade_amount(store, event_id: str, expected_data_revision: int) -> int:
    with store.transaction() as connection:
        _check_revision(connection, expected_data_revision)
        if connection.execute("SELECT 1 FROM manual_trade_amounts WHERE event_id=?", (event_id,)).fetchone() is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kein nachgetragener Betrag für diesen Vorgang")
        return _write(store, connection, event_id, None, "delete")


def undo_manual_trade_amount(store, event_id: str, expected_data_revision: int) -> ManualTradeAmount | None:
    """Stellt den Stand vor der letzten protokollierten Änderung wieder her (auch eine Löschung); selbst protokolliert."""
    with store.transaction() as connection:
        _check_revision(connection, expected_data_revision)
        last = connection.execute("SELECT audit_id,before_json FROM manual_change_log WHERE entity_type=? AND entity_id=? "
                                  "ORDER BY audit_id DESC LIMIT 1", (ENTITY, event_id)).fetchone()
        if last is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Keine Änderung zum Rückgängigmachen")
        previous = json.loads(last["before_json"]) if last["before_json"] else None
        if previous is not None:
            # Einträge vor 0069 kennen keine Art: gewöhnlicher Kauf/Verkauf.
            previous = {key: previous.get(key) for key in ("amount", "currency", "note", "purpose")}
            _check_event(connection, event_id, previous["purpose"])
        current = connection.execute("SELECT 1 FROM manual_trade_amounts WHERE event_id=?", (event_id,)).fetchone()
        if previous is None and current is None:
            # Prüfbefund 5 (12.12.2026): Eintrag schon weg (z. B. mit dem Vorgang zurückgenommen) – kein wirkungsloser Eintrag.
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kein nachgetragener Betrag zum Rückgängigmachen")
        operation = "delete" if previous is None else ("create" if current is None else "update")
        _write(store, connection, event_id, previous, operation, {"undo_of": last["audit_id"]})
        row = connection.execute("SELECT * FROM manual_trade_amounts WHERE event_id=?", (event_id,)).fetchone()
        return _from_row(row) if row is not None else None
