"""Mehrdeutige Übertragsvorschläge eindeutig zuordnen (Nutzerentscheidung 10. Dezember 2026: „Nur eindeutige“).

Mehrdeutige Vorschläge bilden Gruppen (über gemeinsame Ausgangs- oder Eingangsbuchungen verbunden). Je Gruppe wird die
Zuordnung gesucht, die möglichst viele Paare bildet und bei Gleichstand die kleinste Summe der Tagesabstände hat. Sie
wird nur übernommen, wenn alle gleich guten Zuordnungen gleichwertig sind: Sie unterscheiden sich höchstens im Tausch
von Buchungen mit gleichem Konto, Datum, Betrag und gleicher Währung. Sonst bleibt die Gruppe zur Handprüfung offen.
Verknüpft wird weiterhin nur über classify_cash_flow; diese Funktion wählt nur aus.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from portman_v10.application.contracts import AmbiguousTransferPlan, TransferSuggestion, TransferSuggestionPage

# Gruppen mit mehr Ausgängen werden nicht durchsucht (Aufwand wächst exponentiell) und bleiben offen.
MAX_GROUP_OUTFLOWS = 10


def _leg_key(leg) -> tuple:
    return leg.account_id, leg.effective_date, leg.amount.text, leg.currency


def _groups(items) -> list[list[TransferSuggestion]]:
    parent: dict[str, str] = {}

    def find(key):
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    for item in items:
        parent[find("o" + item.outflow.event_id)] = find("i" + item.inflow.event_id)
    groups: dict[str, list] = {}
    for item in items:
        groups.setdefault(find("o" + item.outflow.event_id), []).append(item)
    return list(groups.values())


def _best_matchings(edges) -> list[list[TransferSuggestion]]:
    """Alle Zuordnungen (je Buchung höchstens ein Paar) mit maximaler Paarzahl, dann minimaler Abstandssumme."""
    outflows = sorted({edge.outflow.event_id for edge in edges})
    by_outflow = defaultdict(list)
    for edge in edges:
        by_outflow[edge.outflow.event_id].append(edge)
    best: tuple | None = None
    found: list[list] = []

    def search(index, used, chosen, cost):
        nonlocal best, found
        if index == len(outflows):
            score = (-len(chosen), cost)
            if best is None or score < best:
                best, found = score, [list(chosen)]
            elif score == best:
                found.append(list(chosen))
            return
        search(index + 1, used, chosen, cost)
        for edge in by_outflow[outflows[index]]:
            if edge.inflow.event_id not in used:
                used.add(edge.inflow.event_id)
                chosen.append(edge)
                search(index + 1, used, chosen, cost + edge.day_difference)
                chosen.pop()
                used.discard(edge.inflow.event_id)
    search(0, set(), [], 0)
    return found


def ambiguous_transfer_plan(page: TransferSuggestionPage) -> AmbiguousTransferPlan:
    ambiguous = [item for item in page.items if item.ambiguous]
    pairs: list[TransferSuggestion] = []
    open_groups = 0
    groups = _groups(ambiguous)
    for group in groups:
        if len({item.outflow.event_id for item in group}) > MAX_GROUP_OUTFLOWS:
            open_groups += 1
            continue
        options = _best_matchings(group)
        shapes = {tuple(sorted(Counter((_leg_key(edge.outflow), _leg_key(edge.inflow)) for edge in option).items()))
                  for option in options}
        if len(shapes) == 1 and options[0]:
            pairs.extend(sorted(options[0], key=lambda edge: (edge.outflow.effective_date, edge.outflow.event_id)))
        else:
            open_groups += 1
    pairs.sort(key=lambda edge: (edge.outflow.effective_date, edge.outflow.event_id))
    return AmbiguousTransferPlan(tuple(pairs), len(groups), open_groups, page.data_revision, page.truncated)
