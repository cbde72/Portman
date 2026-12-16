"""Rekonstruktion der Verlustbewegungen aus gebuchten Verkäufen."""
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby

from portman_v10.application.contracts import Account, Instrument, LossOffsetPotRecord, LossOffsetRecord, LossPotActivity, RealizedGain, TaxSubject
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue

ZERO = RationalAmount(0)
GENERAL_ASSETS = {"etf", "fund", "bond", "certificate"}


@dataclass(frozen=True, slots=True)
class LossPotTimingAdjustment:
    day: date
    document_id: str
    source: str


@dataclass(frozen=True, slots=True)
class LossPotComparison:
    day: date
    amount: ExactValue
    calculated: RationalAmount | None
    difference: RationalAmount | None
    document_id: str | None
    reason: str
    timing_adjustment: LossPotTimingAdjustment | None = None
    before: ExactValue | None = None
    evidence_status: str = ""


@dataclass(frozen=True, slots=True)
class LossPotReview:
    bank: str
    owner: str
    pot: str
    as_of: date
    gains: RationalAmount
    losses: RationalAmount
    known_sales: int
    open_sales: int
    bank_balance: ExactValue | None
    document_id: str | None
    current: RationalAmount | None = None
    calculated_at_reference: RationalAmount | None = None
    difference: RationalAmount | None = None
    reason: str = ""
    opening_date: date | None = None
    current_date: date | None = None
    comparisons: tuple[LossPotComparison, ...] = ()
    scope_id: str = ""
    foreign_tax_paid: RationalAmount | None = None
    foreign_tax_creditable: RationalAmount | None = None
    foreign_tax_credited: RationalAmount | None = None

    @property
    def sale_loss_surplus(self) -> RationalAmount | None:
        """Verlustüberhang aus erfassten Verkäufen bei vollständig bewertbaren Verkaufsergebnissen."""
        if self.open_sales or not self.known_sales:
            return None
        return max(ZERO, self.losses - self.gains)


def review_loss_pot_history(year, first_year, accounts, instruments, subjects, sales, records, today, load_records, load_activity,
                           *, institution_settings=None):
    """Führt berechenbare Endstände in das Folgejahr fort. Bei einer Lücke kann ein belegter Jahresendstand neu starten."""
    carry = {}
    previous = load_records(first_year - 1)
    previous_activity = load_activity(first_year - 1)
    review = ()
    for review_year in range(first_year, year + 1):
        bank_records = records if review_year == year else load_records(review_year)
        activity = load_activity(review_year)
        review = review_loss_pots(review_year, accounts, instruments, subjects,
                                  sales if review_year == year else (), bank_records, today,
                                  activity=activity, previous_records=previous, carried=carry, previous_activity=previous_activity,
                                  institution_settings=institution_settings)
        carry = {(row.bank.casefold(), row.scope_id, row.pot): row.current for row in review
                 if row.current is not None and review_year < today.year}
        previous = bank_records
        previous_activity = activity
    return review


def review_loss_pots(
    year: int, accounts: tuple[Account, ...], instruments: tuple[Instrument, ...], subjects: tuple[TaxSubject, ...],
    sales: tuple[RealizedGain, ...], bank_records: tuple[LossOffsetRecord, ...], today: date,
    *, activity: tuple[LossPotActivity, ...] = (), previous_records: tuple[LossOffsetRecord, ...] = (),
    carried: dict[tuple[str, str, str], RationalAmount] | None = None,
    previous_activity: tuple[LossPotActivity, ...] | None = None,
    institution_settings: dict[str, bool] | None = None,
) -> tuple[LossPotReview, ...]:
    """Rechnet steuerliche Beträge je Bank und Steuerbezug bis Jahresende und bis zum Bankstichtag."""
    first_day = date(year, 1, 1)
    last_day = min(date(year, 12, 31), today) if year == today.year else date(year, 12, 31)
    subject_by_account = {}
    for subject in subjects:
        for account_id in subject.account_ids:
            subject_by_account.setdefault(account_id, []).append(subject)

    account_scope = {}
    labels = {}
    for account in accounts:
        bank = (account.institution or "").strip() or "Bank nicht zugeordnet"
        if institution_settings is not None and not institution_settings.get(bank.casefold(), True):
            continue
        assigned = subject_by_account.get(account.account_id, ())
        subject = assigned[0] if len(assigned) == 1 else None
        # Konten ohne eindeutigen Steuerbezug separat ausweisen. Dieselbe Bank kann mehrere Inhaber haben.
        key = (bank.casefold(), subject.tax_subject_id if subject else account.account_id)
        account_scope[account.account_id] = key
        owner = (subject.owner_label or subject.bank_owner_context) if subject else account.name
        labels[key] = (bank, owner)

    references = {}
    checkpoints = {}
    closing = {}
    asset_types = {item.instrument_id: item.asset_type.casefold() for item in instruments}
    previous_day = first_day - timedelta(days=1)
    for record in (*previous_records, *bank_records):
        linked = {account_scope.get(account_id) for account_id in (record.account_id, record.depot_account_id) if account_id}
        if record.currency != "EUR" or len(linked) != 1 or None in linked:
            continue
        scope = next(iter(linked))
        for pot in _loss_values(record):
            key = scope, pot.pot
            after = _nonnegative(pot.after)
            if record.as_of <= previous_day and record.as_of >= previous_day - timedelta(days=2) and after is not None:
                # Späte Vorjahresbelege genügen, wenn danach kein erfasster Vorgang den Topf verändern kann.
                late_activity = record.as_of < previous_day and (
                    previous_activity is None or any(
                        (entry.day is None or record.as_of < entry.day <= previous_day)
                        and (not entry.account_ids or any(account_scope.get(account) in (None, scope) for account in entry.account_ids))
                        and (_activity_pot(entry, asset_types) in (None, pot.pot) or
                             (pot.pot == "OTHER_LOSSES" and _activity_pot(entry, asset_types) == "STOCK_LOSSES"))
                        for entry in previous_activity
                    )
                )
                if not late_activity:
                    closing.setdefault(key, {}).setdefault(record.as_of, set()).add(after)
            if first_day <= record.as_of <= last_day:
                checkpoints.setdefault(key, []).append((record, pot))
                previous = references.get(key)
                if after is not None and (previous is None or record.as_of >= previous[0]):
                    references[key] = (record.as_of, pot.after, record.document_id)

    by_scope = {}
    for sale in sales:
        if scope := account_scope.get(sale.account_id):
            by_scope.setdefault(scope, []).append(sale)

    activity_by_scope = {scope: [] for scope in labels}
    for entry in activity:
        if entry.day is not None and not first_day <= entry.day <= last_day:
            continue
        scopes = {account_scope.get(account_id) for account_id in entry.account_ids}
        bucket = _activity_pot(entry, asset_types)
        if bucket == "skip":
            continue
        if len(scopes) == 1 and None not in scopes:
            activity_by_scope[next(iter(scopes))].append((entry, bucket))
        else:
            # Bei mehreren Steuerbezügen kann die Basis keinem davon sicher zugerechnet werden.
            affected = scopes - {None} or labels.keys()
            for scope in affected:
                activity_by_scope[scope].append((entry, None))

    rows = []
    carried = carried or {}
    for scope, (bank, owner) in sorted(labels.items(), key=lambda item: (*item[1], item[0][1])):
        entries = activity_by_scope[scope]
        stock_key = scope, "STOCK_LOSSES"
        general_key = scope, "OTHER_LOSSES"
        stock_start = _opening(carried.get((*scope, "STOCK_LOSSES")), closing.get(stock_key, {}),
                               checkpoints.get(stock_key, ()), entries, "STOCK_LOSSES", previous_day)
        general_start = _opening(carried.get((*scope, "OTHER_LOSSES")), closing.get(general_key, {}),
                                 checkpoints.get(general_key, ()), entries, "OTHER_LOSSES", previous_day)
        for pot in ("STOCK_LOSSES", "OTHER_LOSSES"):
            as_of, bank_balance, document_id = references.get((scope, pot), (last_day, None, None))
            gains = losses = ZERO
            known = missing = 0
            for sale in by_scope.get(scope, ()):
                if not first_day <= sale.sale_date <= as_of:
                    continue
                asset = asset_types.get(sale.instrument_id)
                if asset == "stock":
                    if pot != "STOCK_LOSSES":
                        continue
                elif asset in GENERAL_ASSETS:
                    if pot != "OTHER_LOSSES":
                        continue
                elif asset in {"crypto", "cash"}:
                    continue
                else:
                    missing += 1
                    continue
                if sale.status != "known" or sale.result is None or sale.currency != "EUR":
                    missing += 1
                    continue
                known += 1
                if sale.result < ZERO:
                    losses -= sale.result
                else:
                    gains += sale.result
            current, reason = _balance(pot, last_day, entries, stock_start, general_start)
            comparisons = _comparisons(pot, checkpoints.get((scope, pot), ()), entries, stock_start, general_start)
            latest = comparisons[-1] if comparisons else None
            if latest is not None:
                as_of, bank_balance, document_id = latest.day, latest.amount, latest.document_id
                reason = reason or latest.reason
            start = stock_start if pot == "STOCK_LOSSES" else general_start
            rows.append(LossPotReview(bank, owner, pot, as_of, gains, losses, known, missing, bank_balance, document_id,
                                      current, latest.calculated if latest else None, latest.difference if latest else None,
                                      reason, start[0] if start else None, last_day, comparisons, scope[1]))
    return tuple(rows)


def review_foreign_tax_pots(year, accounts, subjects, annual_records, bank_records, institution_settings=None):
    """Rechnet den jährlichen Quellensteuertopf aus Bankwerten und vergleicht belegte Stände am gleichen Stichtag.

    Verfügbar ist höchstens die kleinere belegte Summe aus gezahlter und anrechenbarer Quellensteuer. Davon wird die
    bereits angerechnete Quellensteuer abgezogen. Der Topf beginnt je Kalenderjahr bei null.
    """
    account_by_id = {account.account_id: account for account in accounts}
    subject_by_account = {}
    for subject in subjects:
        for account_id in subject.account_ids:
            subject_by_account.setdefault(account_id, []).append(subject)
    aliases = {"baader": "baader bank", "ing": "ing", "comdirect": "comdirect", "fnz": "fnz", "pbb-direkt": "pbb direkt",
               "renault": "renault bank direkt", "bank_of_scotland": "bank of scotland", "chase": "chase"}
    grouped = {}
    for record in annual_records:
        if record.tax_year != year or record.currency != "EUR":
            continue
        record_accounts = ((record.depot_account_id,) if record.depot_account_id else ())
        subject = None
        if record.covers_subject:
            subject = next((candidate for candidate in subjects
                            if any(account_id in candidate.account_ids for account_id in record_accounts)), None)
            if subject is None:
                # Ohne Depotkennung kann die vom Listenaufruf aufgelöste Vollabdeckung über die Steuerbezüge gesucht werden.
                subject = next((candidate for candidate in subjects if candidate.bank_owner_context and
                                any(account_by_id.get(account_id) and (account_by_id[account_id].institution or "").casefold()
                                    == aliases.get(record.bank.casefold(), record.bank.casefold())
                                    for account_id in candidate.account_ids)), None)
            if subject is not None:
                record_accounts = tuple(subject.account_ids)
        for account_id in record_accounts:
            account = account_by_id.get(account_id)
            if account is None:
                continue
            bank = (account.institution or "").strip() or "Bank nicht zugeordnet"
            expected_bank = aliases.get(record.bank.casefold(), record.bank.casefold())
            if bank.casefold() != expected_bank:
                continue
            if institution_settings is not None and not institution_settings.get(bank.casefold(), True):
                continue
            assigned = subject_by_account.get(account_id, ())
            owner_subject = subject if subject in assigned else (assigned[0] if len(assigned) == 1 else None)
            scope_id = owner_subject.tax_subject_id if owner_subject else account_id
            owner = (owner_subject.owner_label or owner_subject.bank_owner_context) if owner_subject else account.name
            grouped.setdefault((bank.casefold(), scope_id), {"bank": bank, "owner": owner, "records": [],
                                                                "end": record.period_end, "account_ids": set()})
            group = grouped[(bank.casefold(), scope_id)]
            if not any(existing.record_id == record.record_id for existing in group["records"]):
                group["records"].append(record)
            group["end"] = max(group["end"], record.period_end)
            group["account_ids"].add(account_id)

    # Ein belegter Banktopf bleibt sichtbar, auch wenn zur Steuerbeziehung noch
    # keine vollständige Jahresbescheinigung mit den Rechenbestandteilen vorliegt.
    for record in bank_records:
        if getattr(record, "currency", "EUR") != "EUR" or not any(pot.pot == "FOREIGN_TAX" for pot in record.pots):
            continue
        record_bank = aliases.get(record.bank.casefold(), record.bank.casefold())
        linked_ids = {account_id for account_id in (record.account_id, record.depot_account_id) if account_id}
        for account_id in linked_ids:
            account = account_by_id.get(account_id)
            if account is None:
                continue
            bank = (account.institution or "").strip() or "Bank nicht zugeordnet"
            if bank.casefold() != record_bank:
                continue
            if institution_settings is not None and not institution_settings.get(bank.casefold(), True):
                continue
            assigned = subject_by_account.get(account_id, ())
            owner_subject = assigned[0] if len(assigned) == 1 else None
            scope_id = owner_subject.tax_subject_id if owner_subject else account_id
            key = bank.casefold(), scope_id
            if key not in grouped:
                owner = (owner_subject.owner_label or owner_subject.bank_owner_context) if owner_subject else account.name
                grouped[key] = {"bank": bank, "owner": owner, "records": [], "end": record.as_of,
                                "account_ids": set()}
            elif not grouped[key]["records"]:
                grouped[key]["end"] = max(grouped[key]["end"], record.as_of)
            grouped[key]["account_ids"].add(account_id)

    output = []
    keys = ("foreign_tax_withheld", "creditable_foreign_tax_arisen", "credited_foreign_tax")
    for (bank_key, scope_id), group in grouped.items():
        # Eine Bescheinigung, die den Steuerbezug vollständig abdeckt, ersetzt etwaige Depot-Teilbescheinigungen.
        records = [record for record in group["records"] if record.covers_subject] or group["records"]
        amounts = {key: [] for key in keys}
        missing = False
        seen_coverages = {}
        for record in records:
            values = {value.key: value.amount for value in record.values}
            # Jahresbescheinigungen sind kumulative Stände. Wiederholte Belege desselben Depots
            # zählen höchstens einmal; abweichende Wiederholungen machen den Wert ungeklärt.
            coverage = "subject" if record.covers_subject else record.depot_account_id
            signature = tuple((key, values[key].text if key in values else None) for key in keys)
            if coverage in seen_coverages:
                if seen_coverages[coverage] != signature:
                    missing = True
                continue
            seen_coverages[coverage] = signature
            for key in keys:
                if key not in values:
                    missing = True
                else:
                    amounts[key].append(RationalAmount.from_decimal(values[key].text))
        paid = creditable = credited = balance = None
        reason = ""
        if missing or any(not amounts[key] for key in keys):
            reason = "Widersprüchliche oder unvollständige Quellensteuerwerte; keine Summe gebildet"
        else:
            paid, creditable, credited = (sum(amounts[key], ZERO) for key in keys)
            balance = max(ZERO, min(paid, creditable) - credited)
        state_matches = []
        accounts_in_scope = group["account_ids"]
        for record in bank_records:
            linked = {account_id for account_id in (record.account_id, record.depot_account_id) if account_id}
            record_bank = aliases.get(record.bank.casefold(), record.bank.casefold())
            if (record_bank == bank_key and record.as_of == group["end"] and linked & accounts_in_scope):
                state = next((pot for pot in record.pots if pot.pot == "FOREIGN_TAX"), None)
                if state and state.after is not None:
                    state_matches.append((record, state))
        values = {state.after.text for _, state in state_matches}
        bank_balance = ExactValue(next(iter(values))) if len(values) == 1 else None
        document_id = state_matches[0][0].document_id if len(values) == 1 and state_matches else None
        calculated = balance if bank_balance is not None else None
        difference = calculated - RationalAmount.from_decimal(bank_balance.text) if calculated is not None else None
        if len(values) > 1:
            reason = "Widersprüchliche gleichdatierte Bankstände; Abweichung nicht berechnet"
        elif not records and bank_balance is not None:
            reason = "Bankstand belegt; Quellensteuerwerte aus Jahresbelegen fehlen"
        comparison = ()
        if bank_balance is not None:
            comparison = (LossPotComparison(group["end"], bank_balance, calculated, difference, document_id, reason),)
        output.append(LossPotReview(group["bank"], group["owner"], "FOREIGN_TAX", group["end"],
                                    paid if paid is not None else ZERO, credited if credited is not None else ZERO, 0, 0, bank_balance, document_id,
                                    balance, calculated, difference, reason, None, group["end"], comparison, scope_id,
                                    paid, creditable, credited))
    return tuple(sorted(output, key=lambda row: (row.bank.casefold(), row.owner.casefold(), row.scope_id)))


def _loss_values(record):
    states = {state.pot: state for state in record.pots}

    def loss_from_signed(value):
        return ExactValue(format(max(Decimal(0), Decimal(value.text).copy_negate()), "f")) if value is not None else None

    for kind, signed in (("STOCK_LOSSES", "STOCK_BALANCE"), ("OTHER_LOSSES", "OTHER_BALANCE")):
        if kind in states:
            yield states[kind]
        elif record.bank == "comdirect" and signed in states:
            state = states[signed]
            yield LossOffsetPotRecord(kind, loss_from_signed(state.before), loss_from_signed(state.after))


def _nonnegative(value):
    if value is not None:
        amount = RationalAmount.from_decimal(value.text)
        if not amount < ZERO:
            return amount
    return None


def _activity_pot(entry, asset_types):
    if entry.kind in {"SELL", "REDEMPTION"}:
        if len(entry.instrument_ids) != 1:
            return None
        asset = asset_types.get(entry.instrument_ids[0])
        if asset == "stock" and entry.kind == "SELL":
            return "STOCK_LOSSES"
        if asset in GENERAL_ASSETS:
            return "OTHER_LOSSES"
        return "skip" if asset == "crypto" else None
    return "OTHER_LOSSES"


def _opening(carried, closing, checkpoints, entries, pot, previous_day):
    if carried is not None:
        return previous_day, carried
    if closing:
        day = max(closing)
        return (day, next(iter(closing[day]))) if len(closing[day]) == 1 else None
    relevant = [entry for entry, bucket in entries if bucket in (None, pot) or pot == "OTHER_LOSSES"]
    if not relevant or any(entry.day is None for entry in relevant):
        return None
    first = min(entry.day for entry in relevant)
    first_entries = [entry for entry in relevant if entry.day == first]
    if len(first_entries) != 1:
        return None
    # Der Vorher-Stand am ersten erfassten Vorgang kann den Start belegen. Sein Nachher-Stand
    # bleibt die Vergleichsgröße; er fließt nicht in die Fortschreibung ein.
    before = {_nonnegative(state.before) for record, state in checkpoints
              if record.as_of == first and record.document_id and record.document_id in first_entries[0].document_ids}
    before.discard(None)
    return (first, next(iter(before))) if len(before) == 1 else None


def _comparisons(pot, checkpoints, entries, stock_start, general_start):
    comparisons = []
    known = [(record, state) for record, state in checkpoints if _nonnegative(state.after) is not None]
    for day, group in groupby(sorted(known, key=lambda pair: pair[0].as_of), key=lambda pair: pair[0].as_of):
        daily = tuple(group)
        if not daily:
            continue
        ordered = _bank_chain(pot, daily) if len(daily) > 1 else daily
        calculated, reason = _balance(pot, day, entries, stock_start, general_start)
        bank_values = {_nonnegative(state.after) for _, state in daily}
        uniform = ordered is None and len(bank_values) == 1 and (
            calculated in bank_values or all(_nonnegative(state.before) in bank_values for _, state in daily)
        )
        same_day = [entry for entry, bucket in entries if entry.day == day
                    and (pot == "OTHER_LOSSES" or bucket in (None, pot))]
        docs = {document for entry in same_day for document in entry.document_ids}
        # Der Tageswert ist nur mit der letzten Buchung einer vollständigen Belegfolge vergleichbar.
        covered = all(any(record.document_id and record.document_id in entry.document_ids for record, _ in daily)
                      for entry in same_day)
        if len(daily) == 1 and daily[0][0].document_id in docs and len(same_day) > 1:
            calculated, reason = None, "Abfolge am Referenztag nicht eindeutig"
        for index, (record, state) in enumerate(ordered or daily):
            evidence_status = ""
            point_value, point_reason = calculated, reason
            if len(daily) > 1:
                if ordered is None and not uniform:
                    point_value, point_reason = None, "Abfolge am Referenztag nicht eindeutig"
                elif not covered or (not uniform and index != len(daily) - 1):
                    point_value, point_reason = None, ""
                    evidence_status = "Bankfolge belegt"
            if point_value is None and not evidence_status and record.document_id and point_reason != "Abfolge am Referenztag nicht eindeutig":
                if day.month == 12 and day.day == 31:
                    evidence_status = "Jahresstand belegt"
                elif record.source in {"LOSS_OFFSET", "TAX_ADJUSTMENT"} and state.before is not None:
                    evidence_status = "Bankausgleich belegt"
                elif state.before is not None:
                    evidence_status = "Bankstand belegt"
            difference = point_value - RationalAmount.from_decimal(state.after.text) if point_value is not None else None
            comparison = LossPotComparison(day, state.after, point_value, difference, record.document_id, point_reason,
                                           before=state.before, evidence_status=evidence_status)
            comparisons.append((record, state, comparison))
    return tuple(
        replace(comparison, timing_adjustment=_timing_adjustment(pot, record, comparison, comparisons[index + 1:], entries))
        if record.source == "TAX_NOTICE_STATE" and comparison.difference is not None and comparison.difference < ZERO
        else comparison
        for index, (record, _state, comparison) in enumerate(comparisons)
    )


def _bank_chain(pot, daily):
    """Ordnet gleich datierte Belege nur über eine eindeutige Kette der gedruckten Salden."""
    signed_kind = "STOCK_BALANCE" if pot == "STOCK_LOSSES" else "OTHER_BALANCE"
    transitions = []
    for record, loss in daily:
        state = next((state for state in record.pots if state.pot == signed_kind), loss) if record.bank == "comdirect" else loss
        if state.before is None or state.after is None:
            return None
        transitions.append((Decimal(state.before.text), Decimal(state.after.text), record, loss))
    first_values = {before for before, _, _, _ in transitions} - {after for _, after, _, _ in transitions}
    if len(first_values) != 1:
        return None
    current = first_values.pop()
    ordered = []
    while transitions:
        choices = [index for index, (before, _, _, _) in enumerate(transitions) if before == current]
        if len(choices) != 1:
            return None
        _, current, record, state = transitions.pop(choices[0])
        ordered.append((record, state))
    return tuple(ordered)


def _timing_adjustment(pot, original, comparison, later, entries):
    """Der nächste geänderte Bankstand muss den offenen Betrag vollständig und belegbar ausgleichen."""
    earlier_amount = RationalAmount.from_decimal(comparison.amount.text)
    for record, state, candidate in later:
        if candidate.day <= comparison.day:
            continue
        if record.bank != original.bank or candidate.calculated != comparison.calculated:
            return None
        if any(entry.day is not None and comparison.day < entry.day <= candidate.day
               and (pot == "OTHER_LOSSES" or bucket in (None, pot)) for entry, bucket in entries):
            return None
        if RationalAmount.from_decimal(candidate.amount.text) == earlier_amount:
            continue
        if (record.source in {"TAX_ADJUSTMENT", "LOSS_OFFSET"} and record.document_id
                and candidate.difference == ZERO and _nonnegative(state.before) == earlier_amount):
            return LossPotTimingAdjustment(candidate.day, record.document_id, record.source)
        return None
    return None


def _balance(pot, day, entries, stock_start, general_start):
    start = stock_start if pot == "STOCK_LOSSES" else general_start
    if start is None or start[0] > day:
        return None, "Anfangsstand fehlt"
    stock_net = other_net = ZERO
    for entry, bucket in entries:
        if entry.day is None or entry.day <= day:
            if bucket == "OTHER_LOSSES" and pot == "STOCK_LOSSES":
                continue
            if bucket is None or entry.basis is None or entry.day is None:
                return None, "Steuerbasis, Datum oder Zuordnung fehlt"
            amount = RationalAmount.from_decimal(entry.basis.text)
            if bucket == "STOCK_LOSSES":
                stock_net += amount
            else:
                other_net += amount
    if pot == "STOCK_LOSSES":
        return max(ZERO, start[1] - stock_net), ""
    if stock_net > ZERO and (stock_start is None or stock_start[0] > day):
        return None, "Anfangsstand des Aktientopfs fehlt"
    remaining_stock_gain = max(ZERO, stock_net - stock_start[1]) if stock_start else ZERO
    return max(ZERO, start[1] - other_net - remaining_stock_gain), ""
