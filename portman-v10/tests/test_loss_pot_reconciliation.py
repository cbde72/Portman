from datetime import date
from types import SimpleNamespace
import unittest

from portman_v10.application.contracts import (
    Account, Instrument, LossOffsetPotRecord, LossPotActivity, LossPotOpening, TaxSubject,
    TaxComponentTotal, TaxComponentValue, TaxNoticeEntry, TaxYearOverview,
)
from portman_v10.application.loss_pot_reconciliation import review_foreign_tax_pots, review_loss_pot_history, review_loss_pots
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue


class LossPotReviewTests(unittest.TestCase):
    def test_manual_opening_starts_at_first_document_and_is_superseded_by_earlier_bank_proof(self):
        account = Account("a", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("a",), 1)
        first = date(2025, 3, 10)
        earlier = date(2025, 2, 1)
        manual = LossPotOpening("baader bank", "owner", "OTHER_LOSSES", 2025, first, ExactValue("50"), "first", 1)
        activity = (LossPotActivity(first, "DIVIDEND", ("a",), (), ("first",), ExactValue("10")),)
        def review(entries, statements=()):
            return review_loss_pots(2025, (account,), (), (subject,), (), statements, date(2025, 12, 31),
                                    activity=entries, manual_openings=(manual,))[1]
        row = review(activity)
        self.assertEqual((row.opening_date, row.opening_amount, row.opening_source, row.current),
                         (first, RationalAmount(50), "manuell", RationalAmount(40)))
        previous = LossPotActivity(earlier, "DIVIDEND", ("a",), (), ("earlier",), ExactValue("2"))
        self.assertEqual(review((previous, *activity)).current, RationalAmount(40),
                         "Ein nachträglicher Beleg vor dem manuell gesetzten Stand wird nicht doppelt berücksichtigt")
        proof = SimpleNamespace(account_id="a", depot_account_id=None, as_of=earlier, currency="EUR", document_id="earlier",
                                bank="baader", source="TAX_NOTICE_STATE",
                                pots=(LossOffsetPotRecord("OTHER_LOSSES", ExactValue("20"), ExactValue("18")),))
        row = review((previous, *activity), (proof,))
        self.assertEqual((row.opening_date, row.opening_amount, row.opening_source, row.current),
                         (earlier, RationalAmount(20), "Bankbeleg", RationalAmount(8)))
        self.assertEqual(row.manual_opening, manual)

    def test_transaction_tax_and_last_credited_bank_amount_supply_foreign_tax_pot(self):
        account = Account("a", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("a",), 1)
        day = date(2025, 12, 20)
        totals = (TaxComponentTotal("tax", "WITHHOLDING_TAX", "EUR", ExactValue("5"), 1, "complete"),
                  TaxComponentTotal("other", "creditable_foreign_tax", "EUR", ExactValue("4"), 1, "complete"))
        notice = TaxNoticeEntry("event", day, "DIVIDEND", "", (), ("a",), ("doc",),
                                (TaxComponentValue("other", "creditable_foreign_tax", "EUR", ExactValue("4")),))
        overview = TaxYearOverview(2025, "owner", totals, (notice,), (), False, 1)
        record = SimpleNamespace(bank="baader", source="TAX_NOTICE_STATE", as_of=day, account_id="a", depot_account_id=None,
                                 document_id="doc", currency="EUR", pots=(LossOffsetPotRecord("CREDITED_FOREIGN_TAX", None, ExactValue("4")),))
        (row,) = review_foreign_tax_pots(2025, (account,), (subject,), (), (record,), transaction_overviews=(overview,))
        self.assertEqual((row.foreign_tax_paid, row.foreign_tax_creditable, row.foreign_tax_credited, row.current),
                         tuple(map(RationalAmount, (5, 4, 4, 0))))
        self.assertIsNone(row.bank_balance)
        annual = SimpleNamespace(record_id="annual", bank="baader", tax_year=2025, currency="EUR",
                                 period_end=date(2025, 12, 31), depot_account_id="a", covers_subject=False,
                                 document_id="annual-doc", values=(SimpleNamespace(key="credited_foreign_tax", amount=ExactValue("4")),))
        (row,) = review_foreign_tax_pots(2025, (account,), (subject,), (annual,), (),
                                         transaction_overviews=(overview,))
        self.assertEqual((row.foreign_tax_paid, row.foreign_tax_creditable, row.foreign_tax_credited, row.current),
                         tuple(map(RationalAmount, (5, 4, 4, 0))))
        self.assertEqual(row.current_date, date(2025, 12, 31))

    def test_institution_setting_pauses_all_loss_pot_calculation_for_only_that_bank(self):
        account = Account("a", "Depot", "position", "depot", "Beispielbank", None, None, True, 1)
        paused = review_loss_pots(2025, (account,), (), (), (), (), date(2025, 12, 31),
                                  institution_settings={"beispielbank": False})
        active = review_loss_pots(2025, (account,), (), (), (), (), date(2025, 12, 31),
                                  institution_settings={"beispielbank": True})
        self.assertEqual(paused, ())
        self.assertEqual(tuple(row.pot for row in active), ("STOCK_LOSSES", "OTHER_LOSSES"))

    def test_foreign_tax_pot_uses_paid_creditable_and_credited_amounts_and_matches_bank(self):
        account = Account("depot", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("depot",), 1)
        end = date(2025, 12, 31)
        annual = SimpleNamespace(record_id="annual", bank="baader", tax_year=2025, currency="EUR", period_end=end,
                                 depot_account_id="depot", covers_subject=False, document_id="annual-doc",
                                 values=tuple(SimpleNamespace(key=key, amount=ExactValue(value)) for key, value in (
                                     ("foreign_tax_withheld", "15"), ("creditable_foreign_tax_arisen", "10"),
                                     ("credited_foreign_tax", "4"))))
        bank = SimpleNamespace(bank="baader", as_of=end, account_id=None, depot_account_id="depot", document_id="bank-doc",
                               pots=(LossOffsetPotRecord("FOREIGN_TAX", None, ExactValue("5.50")),))
        (row,) = review_foreign_tax_pots(2025, (account,), (subject,), (annual,), (bank,))
        self.assertEqual((row.foreign_tax_paid, row.foreign_tax_creditable, row.foreign_tax_credited, row.current),
                         tuple(map(RationalAmount, (15, 10, 4, 6))))
        self.assertEqual((row.bank_balance, row.difference, row.document_id),
                         (ExactValue("5.50"), RationalAmount.from_decimal("0.50"), "bank-doc"))

    def test_foreign_tax_is_independent_by_year_and_unknown_inputs_do_not_become_zero(self):
        account = Account("depot", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("depot",), 1)
        def statement(year, record_id, values):
            return SimpleNamespace(record_id=record_id, bank="baader", tax_year=year, currency="EUR", period_end=date(year, 12, 31),
                                   depot_account_id="depot", covers_subject=False, document_id=record_id,
                                   values=tuple(SimpleNamespace(key=key, amount=ExactValue(value)) for key, value in values))
        complete = statement(2025, "annual-2025", (("foreign_tax_withheld", "15"),
                           ("creditable_foreign_tax_arisen", "10"), ("credited_foreign_tax", "4")))
        later = statement(2026, "annual-2026", (("foreign_tax_withheld", "0"),
                        ("creditable_foreign_tax_arisen", "0"), ("credited_foreign_tax", "0")))
        rows = review_foreign_tax_pots(2026, (account,), (subject,), (complete, later), ())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].current, RationalAmount(0), "Der Quellensteuertopf wird nicht aus dem Vorjahr vorgetragen")
        incomplete = statement(2025, "annual-incomplete", (("foreign_tax_withheld", "15"),
                               ("creditable_foreign_tax_arisen", "10")))
        (unknown,) = review_foreign_tax_pots(2025, (account,), (subject,), (incomplete,), ())
        self.assertIsNone(unknown.current)
        self.assertIn("unvollständige Quellensteuerwerte", unknown.reason)

    def test_foreign_tax_repeated_cumulative_statement_for_same_depot_is_counted_once(self):
        account = Account("depot", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("depot",), 1)
        values = tuple(SimpleNamespace(key=key, amount=ExactValue(value)) for key, value in (
            ("foreign_tax_withheld", "15"), ("creditable_foreign_tax_arisen", "10"), ("credited_foreign_tax", "4")))

        def statement(record_id):
            return SimpleNamespace(record_id=record_id, bank="baader", tax_year=2025, currency="EUR",
                                   period_end=date(2025, 12, 31), depot_account_id="depot", covers_subject=False,
                                   document_id=record_id, values=values)

        rows = review_foreign_tax_pots(2025, (account,), (subject,), (statement("one"), statement("copy")), ())
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].foreign_tax_paid, rows[0].foreign_tax_creditable,
                          rows[0].foreign_tax_credited, rows[0].current),
                         tuple(map(RationalAmount, (15, 10, 4, 6))))

    def test_foreign_tax_conflicting_repeated_statement_stays_unknown(self):
        account = Account("depot", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("depot",), 1)

        def statement(record_id, paid):
            values = tuple(SimpleNamespace(key=key, amount=ExactValue(value)) for key, value in (
                ("foreign_tax_withheld", paid), ("creditable_foreign_tax_arisen", "10"), ("credited_foreign_tax", "4")))
            return SimpleNamespace(record_id=record_id, bank="baader", tax_year=2025, currency="EUR",
                                   period_end=date(2025, 12, 31), depot_account_id="depot", covers_subject=False,
                                   document_id=record_id, values=values)

        (row,) = review_foreign_tax_pots(2025, (account,), (subject,), (statement("one", "15"), statement("corrected", "16")), ())
        self.assertIsNone(row.current)
        self.assertIn("Widersprüchliche", row.reason)

    def test_conflicting_equal_date_bank_references_are_not_selected_arbitrarily(self):
        account = Account("depot", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("depot",), 1)
        end = date(2025, 12, 31)
        annual = SimpleNamespace(record_id="annual", bank="baader", tax_year=2025, currency="EUR", period_end=end,
                                 depot_account_id="depot", covers_subject=False, document_id="annual-doc",
                                 values=tuple(SimpleNamespace(key=key, amount=ExactValue(value)) for key, value in (
                                     ("foreign_tax_withheld", "15"), ("creditable_foreign_tax_arisen", "10"),
                                     ("credited_foreign_tax", "4"))))
        def bank(document, amount):
            return SimpleNamespace(bank="baader", as_of=end, account_id=None, depot_account_id="depot", document_id=document,
                                   pots=(LossOffsetPotRecord("FOREIGN_TAX", None, ExactValue(amount)),))
        (row,) = review_foreign_tax_pots(2025, (account,), (subject,), (annual,), (bank("one", "6"), bank("two", "7")))
        self.assertIsNone(row.bank_balance)
        self.assertIsNone(row.difference)
        self.assertIn("Widersprüchliche gleichdatierte", row.reason)

    def test_foreign_tax_bank_reference_remains_visible_without_annual_statement(self):
        account = Account("depot", "Depot", "position", "depot", "Baader Bank", None, None, True, 1)
        subject = TaxSubject("owner", "Baader", "Inhaber", ("depot",), 1)
        day = date(2025, 12, 31)
        bank = SimpleNamespace(bank="baader", as_of=day, account_id=None, depot_account_id="depot", document_id="bank-doc",
                               pots=(LossOffsetPotRecord("FOREIGN_TAX", None, ExactValue("12")),))
        (row,) = review_foreign_tax_pots(2025, (account,), (subject,), (), (bank,))
        self.assertEqual(row.bank_balance, ExactValue("12"))
        self.assertIsNone(row.current)
        self.assertIn("Jahresbelegen fehlen", row.reason)

    def test_partial_foreign_tax_statements_across_depots_in_one_subject_add_once_each(self):
        accounts = tuple(Account(key, f"Depot {key}", "position", "depot", "Baader Bank", None, None, True, 1)
                         for key in ("one", "two"))
        subject = TaxSubject("owner", "Baader", "Inhaber", ("one", "two"), 1)

        def statement(account_id, record_id):
            values = tuple(SimpleNamespace(key=key, amount=ExactValue(value)) for key, value in (
                ("foreign_tax_withheld", "15"), ("creditable_foreign_tax_arisen", "10"), ("credited_foreign_tax", "4")))
            return SimpleNamespace(record_id=record_id, bank="baader", tax_year=2025, currency="EUR",
                                   period_end=date(2025, 12, 31), depot_account_id=account_id, covers_subject=False,
                                   document_id=record_id, values=values)

        (row,) = review_foreign_tax_pots(2025, accounts, (subject,),
                                         (statement("one", "a"), statement("two", "b")), ())
        self.assertEqual((row.foreign_tax_paid, row.foreign_tax_creditable, row.foreign_tax_credited, row.current),
                         tuple(map(RationalAmount, (30, 20, 8, 12))))

    def test_orders_signed_bank_chain_and_compares_only_end_of_day(self):
        account = Account("a", "Depot", "position", "depot", "comdirect", None, None, True, 1)
        day = date(2025, 1, 2)

        def proof(day, document, before, after):
            return SimpleNamespace(account_id="a", depot_account_id=None, as_of=day, currency="EUR", document_id=document,
                                   bank="comdirect", source="TAX_NOTICE_STATE",
                                   pots=(LossOffsetPotRecord("OTHER_BALANCE", ExactValue(before), ExactValue(after)),))

        prior = proof(date(2024, 12, 30), "prior", "0", "0")
        statements = (proof(day, "second", "10", "15"), proof(day, "first", "0", "10"))
        activity = (LossPotActivity(day, "DIVIDEND", ("a",), (), ("first",), ExactValue("10")),
                    LossPotActivity(day, "DIVIDEND", ("a",), (), ("second",), ExactValue("5")))
        inputs = (2025, (account,), (), (), (), statements, date(2025, 12, 31))
        row = review_loss_pots(*inputs, activity=activity, previous_records=(prior,), previous_activity=())[1]
        self.assertEqual(row.opening_date, date(2024, 12, 30))
        first, second = row.comparisons
        self.assertEqual((first.document_id, first.evidence_status, first.calculated), ("first", "Bankfolge belegt", None))
        self.assertEqual((second.document_id, second.difference), ("second", RationalAmount(0)))
        stale = LossPotActivity(date(2024, 12, 31), "DIVIDEND", ("a",), (), (), None)
        row = review_loss_pots(*inputs, activity=activity, previous_records=(prior,), previous_activity=(stale,))[1]
        self.assertIsNone(row.opening_date)
        self.assertIsNone(row.comparisons[-1].difference)

    def test_computed_year_end_is_carried_without_using_current_bank_reference_as_input(self):
        account = Account("a", "Depot", "position", "depot", "Bank", None, None, True, 1)
        stock = Instrument("s", "Aktie", "stock")
        first = date(2024, 6, 1)
        second = date(2025, 6, 1)

        def proof(day, doc, before, after):
            return SimpleNamespace(account_id=None, depot_account_id="a", as_of=day, currency="EUR", document_id=doc, bank="bank", source="TAX_NOTICE_STATE",
                                   pots=(LossOffsetPotRecord("STOCK_LOSSES", ExactValue(before), ExactValue(after)),))

        activity = {
            2024: (LossPotActivity(first, "SELL", ("a",), ("s",), ("first",), ExactValue("-20")),),
            2025: (LossPotActivity(second, "SELL", ("a",), ("s",), ("second",), ExactValue("6")),),
        }
        records = {2024: (proof(first, "first", "0", "23"),)}
        rows = review_loss_pot_history(2025, 2024, (account,), (stock,), (), (),
                                       (proof(second, "second", "23", "17"),), date(2026, 12, 15),
                                       lambda year: records.get(year, ()), lambda year: activity.get(year, ()))
        self.assertEqual(rows[0].current, RationalAmount(14))
        self.assertEqual(rows[0].difference, RationalAmount(-3))

    def test_rolls_both_pots_from_prior_year_and_matches_reference_date(self):
        account = Account("a", "Depot", "position", "depot", "Bank", None, None, True, 1)
        stock = Instrument("s", "Aktie", "stock")
        fund = Instrument("f", "Fonds", "fund")

        def movement(day, instrument, value, kind="SELL", doc=""):
            return LossPotActivity(date(2025, 5, day), kind, ("a",), (instrument,) if instrument else (),
                                   (doc,) if doc else (), ExactValue(value) if value is not None else None)

        def reference(day, stock_loss, other_loss, doc):
            return SimpleNamespace(account_id=None, depot_account_id="a", as_of=day, currency="EUR", document_id=doc, bank="bank", source="TAX_NOTICE_STATE",
                                   pots=(LossOffsetPotRecord("STOCK_LOSSES", None, ExactValue(stock_loss)),
                                         LossOffsetPotRecord("OTHER_LOSSES", None, ExactValue(other_loss))))

        opening = reference(date(2024, 12, 31), "20", "100", "opening")
        bank = reference(date(2025, 5, 2), "0", "66", "bank")
        activity = (movement(1, "s", "50"), movement(2, None, "5", "INTEREST"),
                    movement(3, "s", "-40"), movement(4, "f", "-10"))
        rows = {row.pot: row for row in review_loss_pots(
            2025, (account,), (stock, fund), (), (), (bank,), date(2026, 12, 15),
            activity=activity, previous_records=(opening,))}
        self.assertEqual(rows["STOCK_LOSSES"].current, RationalAmount(10))
        general = rows["OTHER_LOSSES"]
        self.assertEqual(general.current, RationalAmount(105), "Späterer Aktienverlust stellt den allgemeinen Topf wieder her")
        self.assertEqual(general.calculated_at_reference, RationalAmount(65))
        self.assertEqual(general.difference, RationalAmount(-1))
        self.assertEqual(general.opening_date, date(2024, 12, 31))

    def test_uses_before_value_of_first_proven_sale_and_keeps_unknown_subsequent_basis(self):
        account = Account("a", "Depot", "position", "depot", "Bank", None, None, True, 1)
        stock = Instrument("s", "Aktie", "stock")
        first = date(2025, 10, 31)
        bank = SimpleNamespace(account_id=None, depot_account_id="a", as_of=first, currency="EUR", document_id="proof", bank="bank", source="TAX_NOTICE_STATE",
                               pots=(LossOffsetPotRecord("STOCK_LOSSES", ExactValue("0"), ExactValue("61")),))
        entries = (
            LossPotActivity(first, "SELL", ("a",), ("s",), ("proof",), ExactValue("-60.54")),
            LossPotActivity(date(2025, 12, 1), "SELL", ("a",), ("s",), (), None),
        )
        row = review_loss_pots(2025, (account,), (stock,), (), (), (bank,), date(2026, 12, 15), activity=entries)[0]
        self.assertIsNone(row.current)
        self.assertEqual(row.calculated_at_reference, RationalAmount.from_decimal("60.54"))
        self.assertEqual(row.difference, RationalAmount.from_decimal("-0.46"))
        self.assertIn("Steuerbasis", row.reason)

    def test_fifo_sales_and_bank_reference_are_separate_and_scoped(self):
        accounts = (
            Account("a", "Depot A", "position", "depot", "Bank", None, None, True, 1),
            Account("b", "Depot B", "position", "depot", "Bank", None, None, True, 1),
            Account("c", "Depot C", "position", "depot", "Andere Bank", None, None, True, 1),
        )
        subjects = (TaxSubject("owner-a", "Bank A", "A", ("a",), 1), TaxSubject("owner-b", "Bank B", "B", ("b",), 1))
        instruments = (Instrument("stock", "Aktie", "stock"), Instrument("fund", "Fonds", "fund"))

        def sale(account, instrument, day, result):
            return SimpleNamespace(account_id=account, instrument_id=instrument, sale_date=date(2025, 5, day), currency="EUR",
                                   status="unknown" if result is None else "known",
                                   result=None if result is None else RationalAmount(result))

        sales = (sale("a", "stock", 1, -60), sale("a", "stock", 2, 10), sale("a", "stock", 4, 100),
                 sale("a", "fund", 1, -7), sale("b", "stock", 2, None))
        reference = SimpleNamespace(account_id=None, depot_account_id="a", as_of=date(2025, 5, 3), currency="EUR", document_id="proof",
                                    bank="bank", source="TAX_NOTICE_STATE",
                                    pots=(LossOffsetPotRecord("STOCK_LOSSES", None, ExactValue("70")),))
        unassigned = SimpleNamespace(account_id=None, depot_account_id=None, as_of=date(2025, 12, 31), currency="EUR", document_id="unassigned", bank="bank",
                                     pots=(LossOffsetPotRecord("STOCK_LOSSES", None, ExactValue("999")),))
        rows = {(row.owner, row.pot): row for row in review_loss_pots(
            2025, accounts, instruments, subjects, sales, (reference, unassigned), date(2026, 12, 15))}
        own = rows["A", "STOCK_LOSSES"]
        self.assertEqual((own.gains, own.losses, own.sale_loss_surplus), tuple(map(RationalAmount, (10, 60, 50))))
        self.assertEqual((own.bank_balance, own.document_id), (ExactValue("70"), "proof"))
        self.assertEqual(rows["A", "OTHER_LOSSES"].sale_loss_surplus, RationalAmount(7))
        other_owner = rows["B", "STOCK_LOSSES"]
        self.assertEqual(other_owner.open_sales, 1)
        self.assertIsNone(other_owner.sale_loss_surplus)
        self.assertIsNone(other_owner.bank_balance)
        self.assertIsNone(rows["Depot C", "STOCK_LOSSES"].sale_loss_surplus)

    def test_timing_adjustment_requires_a_proven_full_offset_in_same_tax_subject(self):
        depot = Account("a", "Depot", "position", "depot", "Bank", None, None, True, 1)
        cash = Account("b", "Verrechnung", "cash", "settlement", "Bank", "EUR", None, True, 1)
        subject = TaxSubject("owner", "Bank", "A", ("a", "b"), 1)
        opening_day, sale_day, adjustment_day = date(2024, 12, 31), date(2025, 10, 30), date(2025, 11, 3)

        def proof(day, document, before, after, *, pot, bank="bank", source="TAX_NOTICE_STATE", account="a"):
            return SimpleNamespace(account_id=account, depot_account_id=None, as_of=day, currency="EUR", document_id=document,
                                   bank=bank, source=source,
                                   pots=(LossOffsetPotRecord(pot, ExactValue(before), ExactValue(after)),))

        for pot, asset, source in (
            ("STOCK_LOSSES", "stock", "TAX_ADJUSTMENT"), ("OTHER_LOSSES", "fund", "LOSS_OFFSET"),
        ):
            instrument = Instrument("security", "Titel", asset)
            activities = (
                LossPotActivity(date(2025, 10, 28), "SELL", ("a",), ("security",), (), ExactValue("100")),
                LossPotActivity(sale_day, "SELL", ("a",), ("security",), ("trade",), ExactValue("-20")),
            )
            opening = proof(opening_day, "opening", "0", "0", pot=pot)
            sale = proof(sale_day, "trade", "0", "20", pot=pot)

            def comparisons(adjustment, subjects=(subject,), activity=activities):
                rows = review_loss_pots(2025, (depot, cash), (instrument,), subjects, (), (sale, adjustment), date(2025, 12, 31),
                                        activity=activity, previous_records=(opening,))
                return next(row.comparisons for row in rows if row.pot == pot and any(point.document_id == "trade" for point in row.comparisons))

            adjustment = proof(adjustment_day, "adjustment", "20", "0", pot=pot, source=source, account="b")
            original, matched = comparisons(adjustment)
            self.assertEqual(original.difference, RationalAmount(-20))
            self.assertEqual(original.timing_adjustment.day, adjustment_day)
            self.assertEqual(original.timing_adjustment.document_id, "adjustment")
            self.assertEqual(matched.difference, RationalAmount(0))

            for other in (
                proof(adjustment_day, "wrong-before", "19", "0", pot=pot, source=source, account="b"),
                proof(adjustment_day, "wrong-bank", "20", "0", pot=pot, source=source, account="b", bank="another-bank"),
                proof(adjustment_day, "ordinary-reference", "20", "0", pot=pot, account="b"),
                proof(adjustment_day, None, "20", "0", pot=pot, source=source, account="b"),
                proof(adjustment_day, "partial", "20", "1", pot=pot, source=source, account="b"),
            ):
                self.assertIsNone(comparisons(other)[0].timing_adjustment)
            self.assertIsNone(comparisons(adjustment, subjects=())[0].timing_adjustment)
            intervening = LossPotActivity(date(2025, 10, 31), "SELL", ("a",), ("security",), (), ExactValue("1"))
            self.assertIsNone(comparisons(adjustment, activity=(*activities, intervening))[0].timing_adjustment)
