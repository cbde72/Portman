"""Aggregate parser result and deterministic JSON conversion."""

from dataclasses import dataclass, fields, is_dataclass, replace
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import hashlib
import json
from types import MappingProxyType
from typing import Any, Mapping

from .accounts import Account, AccountBalance, AccountSection
from .depots import Depot, DepotAccountLink, DepotSnapshot
from .events import AdvanceTaxCalculation, AdvanceTaxCarryforward, FinancialEvent, PositionSnapshot
from .cost_reports import CostReport
from .loss_offsets import LossOffsetStatement
from .annual_tax import AnnualTaxStatement
from .evidence import Evidence
from .issues import Issue, IssueNature, IssueSeverity
from .values import FieldValue, MissingValue


SCHEMA_VERSION = "1.29.0"
LEGACY_SCHEMA_VERSIONS = frozenset({"1.5.0", "1.6.0", "1.7.0", "1.8.0", "1.9.0", "1.10.0", "1.11.0", "1.12.0", "1.13.0",
                                    "1.14.0", "1.15.0", "1.16.0", "1.17.0", "1.18.0", "1.19.0", "1.20.0", "1.21.0", "1.22.0",
                                    "1.23.0", "1.24.0", "1.25.0", "1.26.0", "1.27.0"})


def _section_id(document_id: str, identity: str) -> str:
    digest = hashlib.sha256(f"{document_id}\\0{identity}".encode("utf-8")).hexdigest()[:24]
    return f"section-{digest}"


def _account_evidence(account: Account) -> tuple[str, ...]:
    values = (account.bank_name, account.account_name, account.account_type, account.account_number,
              account.iban, account.bic, account.holder_name, account.currency,
              *account.attributes.values(), *account.functions)
    return tuple(dict.fromkeys(evidence_id for value in values for evidence_id in value.evidence_ids))


def _build_account_sections(document_id, accounts, balances, events, evidence, extra_heading_evidence=None):
    extra_heading_evidence = extra_heading_evidence or {}
    evidence_by_id = {item.evidence_id: item for item in evidence}
    event_map = {}
    for event in events:
        for movement in event.cash_movements:
            if movement.account_id:
                event_map.setdefault(movement.account_id, []).append(event)
    balance_map = {}
    for balance in balances:
        balance_map.setdefault(balance.account_id, []).append(balance)
    account_map = {item.account_id: item for item in accounts}
    identities = dict.fromkeys([*(item.account_id for item in accounts), *event_map, *balance_map])
    sections = []
    for account_id in identities:
        account = account_map.get(account_id)
        account_events = event_map.get(account_id, [])
        account_balances = balance_map.get(account_id, [])
        opening = [item for item in account_balances if item.balance_type.value == "opening"]
        closing = [item for item in account_balances if item.balance_type.value == "closing"]
        overview = [item for item in account_balances if item.balance_type.value == "overview"]
        heading_ids = tuple(dict.fromkeys((*(_account_evidence(account) if account else ()), *extra_heading_evidence.get(account_id, ()))))
        ids = list(heading_ids)
        for balance in account_balances:
            ids.extend(balance.as_of.evidence_ids); ids.extend(balance.amount.evidence_ids); ids.extend(balance.currency.evidence_ids)
        for event in account_events:
            ids.extend(event.evidence_ids)
            for movement in event.cash_movements:
                if movement.account_id == account_id: ids.extend(movement.evidence_ids)
        ids = tuple(dict.fromkeys(ids))
        pages = [evidence_by_id[item].page_number for item in ids if item in evidence_by_id]
        lines = [int(evidence_by_id[item].source_ref.rsplit(":", 1)[-1]) for item in ids
                 if item in evidence_by_id and evidence_by_id[item].source_ref.rsplit(":", 1)[-1].isdigit()]
        number = account.account_number if account else FieldValue.unknown()
        card_last_four = FieldValue.unknown()
        if account and account.account_type.value == "CREDIT_CARD" and isinstance(number.value, str):
            digits = "".join(c for c in number.value if c.isdigit())
            if len(digits) >= 4 and number.evidence_ids:
                card_last_four = FieldValue.from_pdf(digits[-4:], number.page_number or 1, *number.evidence_ids)
        heading_source = next((evidence_by_id[item] for item in heading_ids if item in evidence_by_id and
                               evidence_by_id[item].field.casefold() in {"account", "account_heading", "account_section_heading"}), None)
        heading = FieldValue.from_pdf(heading_source.excerpt, heading_source.page_number, heading_source.evidence_id) if heading_source else account.account_name if account else FieldValue.unknown()
        sections.append(AccountSection(
            section_id=_section_id(document_id, account_id), account_id=account_id, heading=heading,
            account_type=account.account_type if account else FieldValue.unknown(),
            account_name=account.account_name if account else FieldValue.unknown(), account_number=number,
            iban=account.iban if account else FieldValue.unknown(), card_last_four=card_last_four,
            page_start=min(pages) if pages else None, page_end=max(pages) if pages else None,
            line_start=min(lines) if lines else None, line_end=max(lines) if lines else None,
            opening_date=opening[0].as_of if len(opening)==1 else FieldValue.unknown(),
            opening_balance=opening[0].amount if len(opening)==1 else FieldValue.unknown(),
            closing_date=closing[0].as_of if len(closing)==1 else FieldValue.unknown(),
            closing_balance=closing[0].amount if len(closing)==1 else FieldValue.unknown(),
            overview_balance=overview[0].amount if len(overview)==1 else FieldValue.unknown(),
            event_ids=tuple(event.event_id for event in account_events), heading_evidence_ids=heading_ids, evidence_ids=ids))
    for event in events:
        for movement in event.cash_movements:
            if movement.account_id is None:
                ids = tuple(movement.evidence_ids)
                pages = [evidence_by_id[item].page_number for item in ids if item in evidence_by_id]
                sections.append(AccountSection(_section_id(document_id, "unassigned:"+movement.movement_id), None,
                                               page_start=min(pages) if pages else None, page_end=max(pages) if pages else None,
                                               event_ids=(event.event_id,), evidence_ids=ids))
    return tuple(sections)

def normalize_result_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Add Phase-0 optional fields while keeping older JSON readable.

    Stored parser runs are intentionally not rewritten.  The adapter creates a
    current in-memory view with explicit defaults for consumers that understand
    the current contract.
    """
    result = deepcopy(dict(payload))
    version = str(result.get("schema_version") or "1.5.0")
    if version not in LEGACY_SCHEMA_VERSIONS and version != SCHEMA_VERSION:
        raise ValueError(f"unsupported parser result schema: {version}")
    for event in result.get("events", ()):
        if isinstance(event, dict):
            for movement in event.get("cash_movements", ()):
                if isinstance(movement, dict):
                    movement.setdefault("account_section_id", None)
                    movement.setdefault("original_amount", MissingValue.UNKNOWN.value)
                    movement.setdefault("original_currency", MissingValue.UNKNOWN.value)
                    movement.setdefault("original_amount_evidence_ids", [])
                    movement.setdefault("status_evidence_ids", [])
                    movement.setdefault("booking_date", MissingValue.UNKNOWN.value)
                    movement.setdefault("booking_date_evidence_ids", [])
                    movement.setdefault("value_date", MissingValue.UNKNOWN.value)
                    movement.setdefault("value_date_evidence_ids", [])
                    movement.setdefault("settlement_route", MissingValue.UNKNOWN.value)
                    movement.setdefault("settlement_route_evidence_ids", [])
            for movement in event.get("security_movements", ()):
                if isinstance(movement, dict):
                    # 4.81 (Schema 1.26.0): Depotbuchungstag der Stückbewegung; ältere Nutzlasten kennen ihn nicht.
                    movement.setdefault("depot_booking_date", MissingValue.UNKNOWN.value)
                    movement.setdefault("depot_booking_date_evidence_ids", [])
            event.setdefault("security_name", MissingValue.UNKNOWN.value)
            event.setdefault("security_wkn", MissingValue.UNKNOWN.value)
            event.setdefault("security_isin", MissingValue.UNKNOWN.value)
            event.setdefault("security_identity_evidence_ids", [])
            event.setdefault("security_ticker", MissingValue.UNKNOWN.value)
            event.setdefault("bank_reference", MissingValue.UNKNOWN.value)
            event.setdefault("bank_reference_status", "MISSING")
            event.setdefault("bank_reference_evidence_ids", [])
            event.setdefault("exchange_rates", [])
            event.setdefault("counterparty", MissingValue.UNKNOWN.value)
            event.setdefault("counterparty_evidence_ids", [])
            event.setdefault("purpose", MissingValue.UNKNOWN.value)
            event.setdefault("purpose_evidence_ids", [])
            event.setdefault("event_date_type", MissingValue.UNKNOWN.value)
            event.setdefault("event_date_evidence_ids", [])
            event.setdefault("value_date", MissingValue.UNKNOWN.value)
            event.setdefault("value_date_evidence_ids", [])
            event.setdefault("reversal_details", None)
            event.setdefault("transfer_details", None)
            event.setdefault("corporate_action_details", None)
            if isinstance(event["corporate_action_details"], dict):
                # 4.59 (Schema 1.21.0): Zielwertpapier eines Umtauschs; ältere Nutzlasten kennen es nicht.
                event["corporate_action_details"].setdefault("target_security_wkn", MissingValue.UNKNOWN.value)
                event["corporate_action_details"].setdefault("target_security_evidence_ids", [])
            event.setdefault("related_bank_reference", MissingValue.UNKNOWN.value)
            event.setdefault("related_bank_reference_evidence_ids", [])
            # Schema 1.29.0: Vorgangskennung; ältere Nutzlasten kennen sie nicht (unbekannt).
            event.setdefault("order_reference", MissingValue.UNKNOWN.value)
            event.setdefault("order_reference_evidence_ids", [])
            for trade in event.get("trades", ()):
                if isinstance(trade, dict):
                    trade.setdefault("booking_date", MissingValue.UNKNOWN.value)
                    trade.setdefault("booking_date_evidence_ids", [])
            for tax in event.get("tax_events", ()):
                if isinstance(tax, dict):
                    tax.setdefault("tax_year_evidence_ids", [])
                    tax.setdefault("accrual_date_evidence_ids", [])
                    tax.setdefault("exemption_order_used_evidence_ids", [])
                    tax.setdefault("gross_income", MissingValue.UNKNOWN.value)
                    tax.setdefault("creditable_foreign_tax", MissingValue.UNKNOWN.value)
                    tax.setdefault("creditable_foreign_tax_evidence_ids", [])
                    tax.setdefault("year_state", None)
                    # Schema 1.27.0: Fundstellen brutto/netto, Fondsart, Vorabpauschalenzeilen, Einlagenrückgewähr.
                    tax.setdefault("assessment_basis_evidence_ids", [])
                    tax.setdefault("taxable_amount_evidence_ids", [])
                    tax.setdefault("fund_type", MissingValue.UNKNOWN.value)
                    tax.setdefault("fund_type_evidence_ids", [])
                    tax.setdefault("advance_rows", [])
                    tax.setdefault("capital_repayment", MissingValue.UNKNOWN.value)
                    tax.setdefault("capital_repayment_evidence_ids", [])
                    for component in tax.get("components", ()):
                        if isinstance(component, dict):
                            component.setdefault("evidence_ids", [])
    for snapshot in result.get("depot_snapshots", ()):
        if isinstance(snapshot, dict):
            snapshot.setdefault("completeness", {
                "value": MissingValue.UNKNOWN.value,
                "source": "NOT_PROVIDED",
                "review_status": "UNREVIEWED",
                "page_number": None,
                "evidence_ids": [],
            })
            for position in snapshot.get("positions", ()):
                if isinstance(position, dict):
                    position.setdefault("custody_type", {
                        "value": MissingValue.UNKNOWN.value,
                        "source": "NOT_PROVIDED",
                        "review_status": "UNREVIEWED",
                        "page_number": None,
                        "evidence_ids": [],
                    })
                    if "market_value_currency" not in position:
                        position["market_value_currency"] = deepcopy(position.get("currency", {
                            "value": MissingValue.UNKNOWN.value,
                            "source": "NOT_PROVIDED",
                            "review_status": "UNREVIEWED",
                            "page_number": None,
                            "evidence_ids": [],
                        }))
                    for field_name in ("purchase_value", "purchase_value_currency", "gain_loss", "gain_loss_currency",
                                       "accrued_interest", "accrued_interest_currency", "security_wkn"):
                        position.setdefault(field_name, {
                            "value": MissingValue.UNKNOWN.value,
                            "source": "NOT_PROVIDED",
                            "review_status": "UNREVIEWED",
                            "page_number": None,
                            "evidence_ids": [],
                        })
    result["schema_version"] = SCHEMA_VERSION
    result.setdefault("account_sections", [])
    result.setdefault("cost_reports", [])
    result.setdefault("annual_tax_statements", [])
    # Schema 1.28.0: Kunden-/Stammnummer der Jahressumme; ältere Nutzlasten kennen sie nicht (unbekannt).
    for statement in result["annual_tax_statements"]:
        if isinstance(statement, dict):
            statement.setdefault("customer_number", MissingValue.UNKNOWN.value)
    return result


def _field_values(value: Any):
    if isinstance(value, FieldValue):
        yield value
    elif is_dataclass(value) and not isinstance(value, type):
        for item in fields(value):
            yield from _field_values(getattr(value, item.name))
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _field_values(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _field_values(item)


def to_json_compatible(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: to_json_compatible(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): to_json_compatible(item) for key, item in sorted(value.items())}
    if isinstance(value, (tuple, list)):
        return [to_json_compatible(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    result_id: str
    document_id: str
    plugin_id: str
    plugin_version: str
    handler_id: str
    schema_version: str = SCHEMA_VERSION
    events: tuple[FinancialEvent, ...] = ()
    snapshots: tuple[PositionSnapshot, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    issues: tuple[Issue, ...] = ()
    attributes: Mapping[str, str | MissingValue] = MappingProxyType({})
    depots: tuple[Depot, ...] = ()
    accounts: tuple[Account, ...] = ()
    depot_snapshots: tuple[DepotSnapshot, ...] = ()
    account_balances: tuple[AccountBalance, ...] = ()
    depot_account_links: tuple[DepotAccountLink, ...] = ()
    tax_calculations: tuple[AdvanceTaxCalculation, ...] = ()
    tax_carryforwards: tuple[AdvanceTaxCarryforward, ...] = ()
    # 4.55 (Schema 1.22.0): Verlustverrechnung bzw. Steuerausgleich, bankneutral.
    loss_offsets: tuple[LossOffsetStatement, ...] = ()
    # 4.68 (Schema 1.24.0): Ex-post-Kostenausweis je Depot und Wertpapier, reine Information.
    cost_reports: tuple[CostReport, ...] = ()
    # B6 (Schema 1.27.0): Jahressummen der Kapitalerträge laut Bank (Erträgnisaufstellung), reine Information.
    annual_tax_statements: tuple[AnnualTaxStatement, ...] = ()
    account_sections: tuple[AccountSection, ...] = ()
    section_unconsumed_evidence_ids: tuple[str, ...] = ()
    section_unconsumed_lines: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not all((self.result_id, self.document_id, self.plugin_id, self.plugin_version, self.handler_id)):
            raise ValueError("result, document, plugin and handler identities are required")
        for name in ("events", "snapshots", "evidence", "issues", "depots", "accounts",
                     "depot_snapshots", "account_balances", "depot_account_links"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        object.__setattr__(self, "tax_calculations", tuple(self.tax_calculations))
        object.__setattr__(self, "tax_carryforwards", tuple(self.tax_carryforwards))
        object.__setattr__(self, "loss_offsets", tuple(self.loss_offsets))
        object.__setattr__(self, "cost_reports", tuple(self.cost_reports))
        object.__setattr__(self, "annual_tax_statements", tuple(self.annual_tax_statements))
        object.__setattr__(self, "attributes", MappingProxyType(dict(sorted(self.attributes.items()))))
        object.__setattr__(self, "account_sections", tuple(self.account_sections))
        object.__setattr__(self, "section_unconsumed_evidence_ids", tuple(dict.fromkeys(self.section_unconsumed_evidence_ids)))
        object.__setattr__(self, "section_unconsumed_lines", tuple(self.section_unconsumed_lines))
        merged_accounts = []
        account_by_id = {}
        heading_evidence: dict[str, list[str]] = {}
        conflict_issues = []
        for account in self.accounts:
            heading_evidence.setdefault(account.account_id, []).extend(_account_evidence(account))
            previous = account_by_id.get(account.account_id)
            if previous is None:
                account_by_id[account.account_id] = account
                merged_accounts.append(account)
                continue
            updates = {}
            for field_name in ("bank_name", "account_name", "account_type", "account_number", "iban", "bic", "currency", "holder_name"):
                left, right = getattr(previous, field_name), getattr(account, field_name)
                if left.value != right.value and not isinstance(left.value, MissingValue) and not isinstance(right.value, MissingValue):
                    updates[field_name] = FieldValue.unknown()
                    evidence_id = next(iter(right.evidence_ids or left.evidence_ids), None)
                    digest = hashlib.sha256(f"{self.document_id}\0{account.account_id}\0{field_name}".encode()).hexdigest()[:20]
                    conflict_issues.append(Issue(
                        f"issue-account-identity-{digest}", "ACCOUNT_SECTION_IDENTITY_CONFLICT", IssueSeverity.ERROR,
                        "Wiederholte Kontoabschnitte widersprechen sich bei einem Identitätsfeld; der Wert bleibt unbekannt.",
                        evidence_id=evidence_id, nature=IssueNature.UNSECURED_ASSIGNMENT,
                    ))
            if updates:
                merged = replace(previous, **updates)
                account_by_id[account.account_id] = merged
                merged_accounts[merged_accounts.index(previous)] = merged
        object.__setattr__(self, "accounts", tuple(merged_accounts))
        object.__setattr__(self, "issues", tuple((*self.issues, *conflict_issues)))
        generated = _build_account_sections(self.document_id, self.accounts, self.account_balances,
                                            self.events, self.evidence,
                                            {key: tuple(dict.fromkeys(value)) for key, value in heading_evidence.items()})
        if not self.account_sections and not any(self.account_balances) and not self.accounts:
            generated = ()
        provided_by_account = {item.account_id: item for item in self.account_sections if item.account_id is not None}
        sections = [provided_by_account.get(item.account_id, item) for item in generated if item.account_id is not None]
        sections.extend(item for item in self.account_sections if item.account_id is None)
        sections.extend(item for item in generated if item.account_id is None)
        section_by_account = {item.account_id: item for item in sections if item.account_id is not None}
        section_by_id = {item.section_id: item for item in sections}
        evidence_by_id = {item.evidence_id: item for item in self.evidence}
        for account_id, account in account_by_id.items():
            section = section_by_account.get(account_id)
            overview = account.attributes.get("overview_balance")
            if section and overview and section.overview_balance.value is MissingValue.UNKNOWN:
                updated = replace(section, overview_balance=overview,
                                  evidence_ids=tuple(dict.fromkeys((*section.evidence_ids, *overview.evidence_ids))))
                sections[sections.index(section)] = updated
                section_by_account[account_id] = updated
                section_by_id[updated.section_id] = updated
        extras = set(self.section_unconsumed_evidence_ids)
        extras.update(item.evidence_id for item in self.evidence
                      if item.field.casefold() in {"unconsumed_amount", "amount_unconsumed", "section_unconsumed_amount"})
        explicit_pairs = set(self.section_unconsumed_lines)
        for _section_reference, evidence_id in explicit_pairs:
            extras.add(evidence_id)
        for section_reference, evidence_id in explicit_pairs:
            target = section_by_id.get(section_reference) or section_by_account.get(section_reference)
            source = evidence_by_id.get(evidence_id)
            if target is None or source is None:
                continue
            line_text = source.source_ref.rsplit(":", 1)[-1]
            line_number = int(line_text) if line_text.isdigit() else None
            updated = replace(target, evidence_ids=tuple(dict.fromkeys((*target.evidence_ids, evidence_id))),
                              page_start=min(target.page_start or source.page_number, source.page_number),
                              page_end=max(target.page_end or source.page_number, source.page_number),
                              line_start=min((*([target.line_start] if target.line_start else []), *([line_number] if line_number else [])), default=None),
                              line_end=max((*([target.line_end] if target.line_end else []), *([line_number] if line_number else [])), default=None))
            sections[sections.index(target)] = updated
            section_by_id[updated.section_id] = updated
            if updated.account_id is not None:
                section_by_account[updated.account_id] = updated
            extras.add(evidence_id)
        for evidence_id in tuple(extras):
            if evidence_id in {pair[1] for pair in explicit_pairs}:
                continue
            source = evidence_by_id.get(evidence_id)
            if source is None:
                continue
            candidates = [item for item in sections if item.page_start is not None and
                          item.page_start <= source.page_number <= (item.page_end or item.page_start)]
            if len(candidates) != 1:
                candidates = [item for item in sections if item.page_start is not None and item.account_id is None and item.page_start <= source.page_number <= (item.page_end or item.page_start)]
            if len(candidates) != 1:
                continue
            target = candidates[0]
            line_text = source.source_ref.rsplit(":", 1)[-1]
            line_number = int(line_text) if line_text.isdigit() else None
            updated = replace(target, evidence_ids=tuple(dict.fromkeys((*target.evidence_ids, evidence_id))),
                              line_start=min((*([target.line_start] if target.line_start else []), *([line_number] if line_number else [])), default=None),
                              line_end=max((*([target.line_end] if target.line_end else []), *([line_number] if line_number else [])), default=None))
            sections[sections.index(target)] = updated
        object.__setattr__(self, "account_sections", tuple(sections))
        object.__setattr__(self, "section_unconsumed_evidence_ids", tuple(sorted(extras)))
        section_by_account = {item.account_id: item for item in self.account_sections if item.account_id is not None}
        section_for_evidence = {evidence_id: section for section in self.account_sections for evidence_id in section.evidence_ids}
        section_issues = []
        for section in self.account_sections:
            if section.account_id is None:
                continue
            opening, closing = section.opening_balance.value, section.closing_balance.value
            if isinstance(opening, Decimal) and isinstance(closing, Decimal):
                total = sum((movement.amount for event in self.events for movement in event.cash_movements
                             if movement.account_id == section.account_id and movement.status.value == "ACTUAL"), Decimal())
                if opening + total != closing and not any(issue.code in {"BALANCE_MISMATCH", "HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED"} and
                        (issue.account_section_id == section.section_id or issue.evidence_id in section.evidence_ids)
                        for issue in self.issues):
                    evidence_id = next(iter(section.closing_balance.evidence_ids or section.opening_balance.evidence_ids), None)
                    digest = hashlib.sha256(f"{self.document_id}\0{section.section_id}\0balance".encode()).hexdigest()[:20]
                    section_issues.append(Issue(f"issue-section-balance-{digest}", "BALANCE_MISMATCH", IssueSeverity.ERROR,
                                                "Anfangssaldo plus tatsächliche Geldbewegungen entspricht nicht dem Endsaldo dieses Kontoabschnitts.",
                                                evidence_id=evidence_id, nature=IssueNature.MATHEMATICAL_INCONSISTENCY,
                                                account_section_id=section.section_id))
            if isinstance(section.overview_balance.value, Decimal) and isinstance(closing, Decimal) and section.overview_balance.value != closing:
                evidence_id = next(iter(section.overview_balance.evidence_ids or section.closing_balance.evidence_ids), None)
                digest = hashlib.sha256(f"{self.document_id}\0{section.section_id}\0overview".encode()).hexdigest()[:20]
                section_issues.append(Issue(f"issue-section-overview-{digest}", "OVERVIEW_BALANCE_MISMATCH", IssueSeverity.ERROR,
                                            "Der Übersichtssaldo entspricht nicht dem Schlusssaldo dieses Kontoabschnitts.",
                                            evidence_id=evidence_id, nature=IssueNature.MATHEMATICAL_INCONSISTENCY,
                                            account_section_id=section.section_id))
        for evidence_id in extras:
            section = section_for_evidence.get(evidence_id)
            if section is not None:
                digest = hashlib.sha256(f"{self.document_id}\0{section.section_id}\0{evidence_id}\0unconsumed".encode()).hexdigest()[:20]
                section_issues.append(Issue(f"issue-section-unconsumed-{digest}", "SECTION_UNCONSUMED_AMOUNT", IssueSeverity.ERROR,
                                            "Betragszeile innerhalb des Kontoabschnitts wurde keiner Buchung oder bekannten Zeile zugeordnet.",
                                            evidence_id=evidence_id, nature=IssueNature.MISSING_INFORMATION,
                                            account_section_id=section.section_id))
        if section_issues:
            object.__setattr__(self, "issues", tuple((*self.issues, *section_issues)))
        linked_events = []
        for event in self.events:
            movements = tuple(replace(movement, account_section_id=(section_by_account[movement.account_id].section_id
                             if movement.account_id in section_by_account else movement.account_section_id))
                              for movement in event.cash_movements)
            linked_events.append(replace(event, cash_movements=movements) if event.cash_movements else event)
        object.__setattr__(self, "events", tuple(linked_events))
        object.__setattr__(self, "issues", tuple(replace(issue, account_section_id=section_for_evidence[issue.evidence_id].section_id)
                                                    if issue.account_section_id is None and issue.evidence_id in section_for_evidence
                                                    and issue.code in {"BALANCE_MISMATCH", "OVERVIEW_BALANCE_MISMATCH", "SECTION_UNCONSUMED_AMOUNT"}
                                                    else issue for issue in self.issues))
        evidence_ids = [item.evidence_id for item in self.evidence]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("evidence identities must be unique")
        if any(item.document_id != self.document_id for item in self.evidence):
            raise ValueError("evidence must reference the parsed document")
        evidence_by_id = {item.evidence_id: item for item in self.evidence}
        master_data = (self.depots, self.accounts, self.depot_snapshots,
                       self.account_balances, self.depot_account_links, self.account_sections)
        for sourced in _field_values(master_data):
            for evidence_id in sourced.evidence_ids:
                evidence = evidence_by_id.get(evidence_id)
                if evidence is None:
                    raise ValueError(f"field value references unknown Evidence {evidence_id}")
                if sourced.page_number is not None and evidence.page_number != sourced.page_number:
                    raise ValueError(f"field value page differs from Evidence {evidence_id}")
        event_ids = [item.event_id for item in self.events]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("event identities must be unique")
        for values, attribute in ((self.depots, "depot_id"), (self.accounts, "account_id"),
                                  (self.depot_snapshots, "snapshot_id"),
                                  (self.account_balances, "balance_id"),
                                  (self.depot_account_links, "link_id")):
            identities = [getattr(item, attribute) for item in values]
            if len(identities) != len(set(identities)):
                raise ValueError(f"{attribute} identities must be unique")
        depot_ids = {item.depot_id for item in self.depots}
        account_ids = {item.account_id for item in self.accounts}
        if any(item.depot_id not in depot_ids for item in self.depot_snapshots):
            raise ValueError("depot snapshots must reference a known depot")
        if any(item.account_id not in account_ids for item in self.account_balances):
            raise ValueError("account balances must reference a known account")
        section_ids = [item.section_id for item in self.account_sections]
        if len(section_ids) != len(set(section_ids)):
            raise ValueError("account section identities must be unique")
        section_accounts = [item.account_id for item in self.account_sections if item.account_id is not None]
        if len(section_accounts) != len(set(section_accounts)):
            raise ValueError("each account must have one account section per document")
        section_ids_set = set(section_ids)
        if any(movement.account_section_id is not None and movement.account_section_id not in section_ids_set
               for event in self.events for movement in event.cash_movements):
            raise ValueError("cash movement references an unknown account section")
        if any(item.depot_id not in depot_ids or item.account_id not in account_ids
               for item in self.depot_account_links):
            raise ValueError("depot-account links must reference known identities")

    def to_dict(self) -> dict[str, Any]:
        return to_json_compatible(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
