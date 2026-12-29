"""Analyse-Reiter „Korrelation“ (V10-393): alle Positionen der Depotauswahl; die Werte kommen aus dem Kern."""

from __future__ import annotations

from portman_v10.application.watchlist import KEY_PREFIX
from portman_v10.web import neu as neu_view

YEARS = (1, 3)


def tone(value: float | None) -> str:
    return "" if value is None else f"corr-{'n' if value < 0 else 'p'}{min(int(abs(value) * 5), 4)}"


def correlation_view(report, names: dict, percent, query: str = "") -> dict:
    def name(key):
        return names.get(key, "Wertpapier")

    def text(value):
        return "–" if value is None else neu_view.de_number(f"{value:.2f}", min_decimals=2)

    def pair(item):
        return {"left": name(item.left), "right": name(item.right), "value": text(item.value), "weeks": item.weeks}

    needle = query.casefold()
    return {
        "heads": [{"number": index, "name": name(key)} for index, key in enumerate(report.keys, 1)],
        "rows": [{"number": index + 1, "name": name(key), "weight": "kein Bestand" if key.startswith(KEY_PREFIX) else percent(report.weights[index], 2) + " %",
                  "cells": [{"text": text(value), "tone": tone(value), "weeks": report.weeks[index][column]}
                            for column, value in enumerate(report.values[index])]}
                 for index, key in enumerate(report.keys) if needle in name(key).casefold()],
        "highest": [pair(item) for item in report.highest], "lowest": [pair(item) for item in report.lowest],
        "since": neu_view.german_date(report.since), "until": neu_view.german_date(report.until),
        "covered": percent(report.covered, 1), "missing": [name(key) for key in report.missing],
        "min_weeks": report.min_weeks, "data_revision": report.data_revision}
