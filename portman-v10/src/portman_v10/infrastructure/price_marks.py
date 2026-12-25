"""Ablage der Kursmarken (V10-400) als ``kursmarken.json`` im Datenordner und letzter Kurs dazu."""
from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Lock

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.price_marks import STALE_DAYS, MarkQuote, PriceMarks
from portman_v10.domain.rational import RationalAmount

MARKS_NAME = "kursmarken.json"
_lock = Lock()


def _read(folder: Path) -> dict:
    try:
        raw = json.loads((folder / MARKS_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Die Datei enthält keine Kursmarken.")
    return raw


def _parse(item) -> PriceMarks | None:
    if not isinstance(item, dict) or not all(isinstance(item.get(field), (str, type(None))) for field in ("lower", "upper", "note")):
        return None
    try:
        value = PriceMarks(*(Decimal(item[field]) if item.get(field) else None for field in ("lower", "upper")), item.get("note") or "")
    except InvalidOperation:
        return None
    return None if value.is_empty() or value.problem() else value


def load_marks(folder: Path) -> dict[str, PriceMarks]:
    """Fehlende Datei: keine Marken. Eine unlesbare Datei wird gemeldet, sonst blieben Hinweise unbemerkt aus."""
    try:
        raw = _read(folder)
    except (OSError, ValueError) as failure:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{MARKS_NAME} ist nicht lesbar.") from failure
    return {key: value for key, item in raw.items() if (value := _parse(item)) is not None}


def save_marks(folder: Path, instrument_id: str, value: PriceMarks) -> None:
    if problem := value.problem():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    with _lock:
        try:
            raw = _read(folder)
        except (OSError, ValueError) as failure:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{MARKS_NAME} ist nicht lesbar und wurde nicht verändert.") from failure
        raw.pop(instrument_id, None)
        if not value.is_empty():
            raw[instrument_id] = {"lower": format(value.lower, "f") if value.lower is not None else None,
                                  "upper": format(value.upper, "f") if value.upper is not None else None, "note": value.note}
        temporary = (folder / MARKS_NAME).with_suffix(".tmp")
        temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, folder / MARKS_NAME)


def latest_quotes(service, instrument_ids: tuple[str, ...], today: date) -> dict[str, MarkQuote]:
    """Gespeicherter Kurs (live, Schlusskurs, Report, Handel) in EUR; ist er älter als STALE_DAYS, der Datenserver."""
    from portman_v10.infrastructure.performance_bridge import _PriceBook, _RateBook

    quotes: dict[str, MarkQuote] = {}
    with closing(service.store.connect()) as connection:
        prices, rates = _PriceBook(connection), _RateBook(connection)
        for instrument_id in instrument_ids:
            price = prices.adjust_for_date(instrument_id, prices.at(instrument_id, today), today)
            value = rates.convert(price.price, price.currency, "EUR", price.day) if price is not None else None
            if value is not None:
                quotes[instrument_id] = MarkQuote(value, price.day)
    for instrument_id in instrument_ids:
        known = quotes.get(instrument_id)
        if known is not None and (today - known.day).days <= STALE_DAYS:
            continue
        try:
            closes, error = service._daily_closes(service.store.get_instrument(instrument_id))
        except ApplicationError:
            continue   # Wertpapier inzwischen gelöscht oder zusammengeführt
        if error:
            break      # Datenserver nicht erreichbar: nicht für jede Marke erneut auf die Zeitüberschreitung warten
        usable = [item for item in closes if item[0] <= today]
        if usable and (known is None or known.day < usable[-1][0]):
            quotes[instrument_id] = MarkQuote(RationalAmount.from_decimal(format(usable[-1][1], "f")), usable[-1][0])
    return quotes


__all__ = ["MARKS_NAME", "latest_quotes", "load_marks", "save_marks"]
