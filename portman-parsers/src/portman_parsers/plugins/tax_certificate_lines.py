"""Jahressummen aus amtlichen Steuerbescheinigungen in Zeilenlage (Renault ab 2020, Bank of Scotland).

Gelesen werden nur zwei streng begrenzte Lagen, in denen jeder Betrag eindeutig bei seiner Bezeichnung steht:

* **Betrag vor Bezeichnung** (Renault ab Kalenderjahr 2020): „<Betrag> <Bezeichnung>“ oder „<Betrag>“ und darunter
  „<Bezeichnung>“, danach höchstens zwei Erläuterungszeilen ohne Betrag und „Zeile n Anlage KAP“. Steht der Betrag
  allein auf seiner Zeile, darf die Zeile davor kein alleinstehender Betrag sein (gestapelte Beträge = Spaltenlage).
* **Bezeichnung, Formularzeile, Betrag** (Bank of Scotland): „<Bezeichnung>“, „Zeile n Anlage KAP“, höchstens zwei
  Erläuterungszeilen ohne Betrag und „<Betrag> Euro“.

Jede Bezeichnung muss genau einmal in genau einer der beiden Lagen vorkommen, sonst bleibt der Wert unbekannt (nie 0).
Die ältere Spaltenlage (Beträge getrennt von den Bezeichnungen, z. B. Renault bis Kalenderjahr 2019) liefert keine
Werte. Bankwerte werden nie summiert; V10 zeigt sie nur als „Jahressummen laut Bank“ an.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import re

from portman_parsers.api import AnnualTaxStatement, AnnualTaxValue, MissingValue
from portman_parsers.utilities import stable_id

AMOUNT = r"-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
# Bezeichnung laut Formular → fester Schlüssel; jede Bezeichnung steht allein auf ihrer Zeile.
LABELS = (
    ("income_after_loss_offset", r"Höhe\s+der\s+Kapitalerträge"),
    ("exemption_used", r"Höhe\s+des\s+in\s+Anspruch\s+genommenen\s+Sparer-Pauschbetrages"),
    ("capital_gains_tax", r"Kapitalertragsteuer"),
    ("solidarity_surcharge", r"Solidaritätszuschlag"),
    ("church_tax", r"Kirchensteuer\s+zur\s+Kapitalertragsteuer"),
)
FORM_LINE = r"Zeile[ \t]+(?P<line>\d+)(?:[ \t]+oder[ \t]+\d+)?[ \t]+Anlage[ \t]+KAP[ \t]*"
# Erläuterungszeile: weder Betrag am Zeilenanfang noch Formularzeile.
# Die Ausschlussprüfung umfasst den ganzen eingerückten Zeilenanfang, damit Backtracking sie nicht umgeht.
NOTE = r"(?:(?![ \t]*(?:" + AMOUNT + r"\b|Zeile\b))[^\n]*\n){0,2}"
YEAR = re.compile(r"f.r\s+das\s+Kalenderjahr\s+(?P<year>(?:19|20|21)\d{2})\b", re.I)


def _number(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


AMOUNT_LINE = re.compile(r"[ \t]*" + AMOUNT + r"[ \t]*")


def _stacked(text: str, start: int) -> bool:
    """Prüfbefund M4 (0.65.1): Die Zeile vor einem alleinstehenden Betrag ist ebenfalls ein alleinstehender Betrag."""
    previous = text[:start].rstrip("\n").rsplit("\n", 1)[-1] if start else ""
    return bool(AMOUNT_LINE.fullmatch(previous))


def _patterns(label: str):
    before = re.compile(r"(?m)^[ \t]*(?P<amount>" + AMOUNT + r")(?:[ \t]+|(?P<alone>[ \t]*\n[ \t]*))" + label + r"[ \t]*\n"
                        + NOTE + r"[ \t]*" + FORM_LINE + r"$")
    after = re.compile(r"(?m)^[ \t]*" + label + r"[ \t]*\n[ \t]*" + FORM_LINE + r"\n" + NOTE
                       + r"[ \t]*(?P<amount>" + AMOUNT + r")[ \t]+Euro[ \t]*$")
    return before, after


def certificate_statement(document, page, bank_id: str, customer_number, record):
    """Jahressumme einer Bescheinigungsseite oder ``None``. ``record(field, page, excerpt)`` liefert die Fundstelle.

    Steuerjahr nur aus genau einem „für das Kalenderjahr JJJJ“. Kennung aus Bank, Kundennummer und Steuerjahr:
    eine Neuausstellung derselben Bescheinigung ersetzt in V10 die frühere (zuletzt übernommener Import)."""
    years = {match.group("year") for match in YEAR.finditer(page.text)}
    if len(years) != 1:
        return None
    values = []
    for key, label in LABELS:
        rows = [row for pattern in _patterns(label) for row in pattern.finditer(page.text)
                if not ("alone" in row.groupdict() and row.group("alone") is not None and _stacked(page.text, row.start()))]
        if len(rows) != 1:
            continue
        row = rows[0]
        evidence_id = record("annual_" + key, page, row.group(0).strip())
        values.append(AnnualTaxValue(key, _number(row.group("amount")), re.sub(r"\\s\+", " ", label),
                                     int(row.group("line")), (evidence_id,)))
    if not values:
        return None
    year = int(next(iter(years)))
    year_match = YEAR.search(page.text)
    year_id = record("tax_year", page, year_match.group(0))
    # MissingValue ist ein StrEnum: ausdrücklich ausschließen, sonst teilten sich Belege ohne Kundennummer eine Kennung.
    known = isinstance(customer_number, str) and not isinstance(customer_number, MissingValue)
    identity = stable_id("annual-tax", bank_id, customer_number if known else document.document_id, year)
    return AnnualTaxStatement(identity, document.document_id, bank_id, year, date(year, 1, 1), date(year, 12, 31),
                              tuple(values), evidence_ids=(year_id, *(i for value in values for i in value.evidence_ids)),
                              customer_number=customer_number)


# pbb-Anbindung (0.67.0): dritte Lage „<Bezeichnung> <Betrag> EUR“, höchstens zwei Erläuterungszeilen ohne Betrag und ohne
# Formularzeile, dann „-Zeile n Anlage KAP-“ (pbb direkt). Erläuterungszeilen dürfen weder mit „-Zeile“/„Zeile“ beginnen
# noch einen Betrag mit „EUR“ tragen, damit keine fremde Formularzeile übernommen wird.
INLINE_NOTE = r"(?:(?![ \t]*-?Zeile\b)(?![^\n]*" + AMOUNT + r"[ \t]+EUR)[^\n]*\n){0,2}"


def inline_rows(text: str):
    """Treffer der Lage „Bezeichnung Betrag EUR / -Zeile n Anlage KAP-“ je Schlüssel: [(Schlüssel, Bezeichnung, Match)]."""
    found = []
    for key, label in LABELS:
        pattern = re.compile(r"(?m)^[ \t]*" + label + r"[ \t]+(?P<amount>" + AMOUNT + r")[ \t]+EUR[ \t]*\n" + INLINE_NOTE
                             + r"[ \t]*-?" + FORM_LINE + r"-?[ \t]*$")
        found.extend((key, re.sub(r"\\s\+", " ", label), match) for match in pattern.finditer(text))
    return found


def inline_value(key: str, label: str, match, evidence_id: str) -> AnnualTaxValue:
    return AnnualTaxValue(key, _number(match.group("amount")), label, int(match.group("line")), (evidence_id,))
