"""Serialisierung paginierter Anwendungsdaten ohne Verlust exakter Werte."""
import csv
import io
import json
from typing import Literal

from portman_v10.application.contracts import ApplicationError, ErrorCode


TRANSACTION_FIELDS = ["event_id", "booking_date", "kind", "description", "completeness", "cash_flow_classification", "transfer_pair_event_id", "account_id", "account", "currency", "amount", "instrument_id", "instrument", "quantity"]
BALANCE_FIELDS = ["as_of", "account_id", "account", "asset_key", "currency", "instrument_id", "instrument", "value", "rational_value", "completeness"]


def render_export_page(rows: list[dict], format: Literal["csv", "json"], fields: list[str] | None = None) -> str:
    if format not in {"csv", "json"}:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Exportformat muss csv oder json sein")
    if format == "json":
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    output = io.StringIO(newline="")
    columns = fields or (list(rows[0]) if rows else [])
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="raise", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def export_cursor(cursor: str | None, revision: int) -> int:
    if cursor is None:
        return 0
    try:
        cursor_revision, cursor_offset = cursor.split(":", 1)
        offset = int(cursor_offset)
        if int(cursor_revision) != revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Exportdaten wurden geändert; Export neu starten")
        if offset < 0:
            raise ValueError("negativer Cursor")
        return offset
    except ValueError as error:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Exportcursor ungültig") from error

