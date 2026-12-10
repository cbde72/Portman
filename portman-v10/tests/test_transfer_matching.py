"""Mehrdeutige Übertragsvorschläge eindeutig zuordnen (Nutzerentscheidung 10. Dezember 2026: „Nur eindeutige“)."""
from datetime import date
import unittest

from portman_v10.application.contracts import TransferSuggestion, TransferSuggestionLeg, TransferSuggestionPage
from portman_v10.application.transfer_matching import ambiguous_transfer_plan
from portman_v10.domain.values import ExactValue


def leg(event_id, account, day, amount):
    return TransferSuggestionLeg(event_id, account, date(2026, 3, day), ExactValue(amount), "EUR", event_id)


def edge(outflow, inflow, ambiguous=True):
    return TransferSuggestion(outflow, inflow, abs((inflow.effective_date - outflow.effective_date).days), ambiguous)


def plan(*edges):
    return ambiguous_transfer_plan(TransferSuggestionPage(tuple(edges), 7, False))


def pairs(result):
    return sorted((item.outflow.event_id, item.inflow.event_id) for item in result.pairs)


class AmbiguousTransferPlanTests(unittest.TestCase):
    def test_smallest_day_difference_wins_and_unique_proposals_are_ignored(self):
        out = leg("out", "giro", 2, "-100")
        result = plan(edge(out, leg("near", "tg", 3, "100")), edge(out, leg("far", "tg", 4, "100")),
                      edge(leg("u-out", "giro", 9, "-5"), leg("u-in", "tg", 9, "5"), ambiguous=False))
        self.assertEqual(pairs(result), [("out", "near")])
        self.assertEqual((result.group_count, result.open_group_count, result.data_revision), (1, 0, 7))

    def test_chain_is_resolved_by_maximum_number_of_pairs(self):
        # A → B → C am selben Tag: nur die Zuordnung mit zwei Paaren verknüpft beide Bewegungen.
        a_out, b_out = leg("a-out", "A", 3, "-307.45"), leg("b-out", "B", 3, "-307.45")
        b_in, c_in = leg("b-in", "B", 3, "307.45"), leg("c-in", "C", 3, "307.45")
        result = plan(edge(a_out, c_in), edge(a_out, b_in), edge(b_out, c_in))
        self.assertEqual(pairs(result), [("a-out", "b-in"), ("b-out", "c-in")])

    def test_equivalent_twins_are_linked_one_to_one(self):
        outs = [leg(f"o{index}", "giro", 6, "-0.1") for index in range(3)]
        ins = [leg(f"i{index}", "tg", 6, "0.1") for index in range(3)]
        result = plan(*(edge(outflow, inflow) for outflow in outs for inflow in ins))
        self.assertEqual(len(result.pairs), 3)
        self.assertEqual(len({item.inflow.event_id for item in result.pairs}), 3, "jede Buchung höchstens einmal")
        surplus = plan(edge(leg("x1", "giro", 5, "-2000"), leg("y", "tg", 5, "2000")),
                       edge(leg("x2", "giro", 5, "-2000"), leg("y", "tg", 5, "2000")))
        self.assertEqual(len(surplus.pairs), 1, "gleichwertige Ausgänge: einer wird verknüpft, einer bleibt")

    def test_equally_good_different_assignments_stay_open(self):
        out = leg("out", "giro", 2, "-70")
        result = plan(edge(out, leg("before", "tg", 1, "70")), edge(out, leg("after", "tg", 3, "70")))
        self.assertEqual(pairs(result), [])
        self.assertEqual((result.group_count, result.open_group_count), (1, 1))


if __name__ == "__main__":
    unittest.main()
