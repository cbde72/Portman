"""Persistiert ausschließlich normalisierte V10-Vorschau-DTOs, nie Parserdumps."""
from dataclasses import asdict
from datetime import date
import json

from portman_v10.application.contracts import (
    Conflict, ConflictDecision, ErrorCode, ImportDocumentResult, ImportPreview, LinkTarget, PreviewAccountSection, PreviewBalanceCheck,
    FieldEvidence, PreviewComponent, PreviewDate, PreviewEvidence, PreviewIssue, PreviewItem,
    PreviewMovement, PreviewReportPosition, PreviewReportSnapshot, RecordedDecision,
)
from portman_v10.domain.values import ExactValue


def _json_value(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, ExactValue):
        return {"text": value.text}
    if isinstance(value, ErrorCode):
        return value.value
    raise TypeError(type(value).__name__)


def encode_preview(preview: ImportPreview) -> str:
    return json.dumps(asdict(preview), default=_json_value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _exact(value):
    return ExactValue(value["text"]) if value is not None else None


def decode_preview(payload: str, *, revision: int | None = None, data_revision: int | None = None) -> ImportPreview:
    raw = json.loads(payload)
    items = []
    for item in raw["items"]:
        movements = tuple(PreviewMovement(**{**m, "amount": _exact(m["amount"]), "date": date.fromisoformat(m["date"]) if m["date"] else None,
                                              "status_evidence_ids": tuple(m.get("status_evidence_ids", ())),
                                              "booking_date": date.fromisoformat(m["booking_date"]) if m.get("booking_date") else None,
                                              "booking_date_evidence_ids": tuple(m.get("booking_date_evidence_ids", ())),
                                              "value_date": date.fromisoformat(m["value_date"]) if m.get("value_date") else None,
                                              "value_date_evidence_ids": tuple(m.get("value_date_evidence_ids", ())),
                                              "section_opening_date": date.fromisoformat(m["section_opening_date"]) if m.get("section_opening_date") else None,
                                              "section_opening_balance": _exact(m.get("section_opening_balance")),
                                              "section_closing_date": date.fromisoformat(m["section_closing_date"]) if m.get("section_closing_date") else None,
                                              "section_closing_balance": _exact(m.get("section_closing_balance")),
                                              "section_previous_closing_date": date.fromisoformat(m["section_previous_closing_date"]) if m.get("section_previous_closing_date") else None,
                                              "section_previous_closing_balance": _exact(m.get("section_previous_closing_balance")),
                                              "section_evidence_ids": tuple(m.get("section_evidence_ids", ())),
                                             "account_suggestions": tuple(m.get("account_suggestions", ())),
                                             "instrument_isin_evidence_ids": tuple(m.get("instrument_isin_evidence_ids", ())),
                                             "instrument_wkn_evidence_ids": tuple(m.get("instrument_wkn_evidence_ids", ())),
                                             "instrument_name_evidence_ids": tuple(m.get("instrument_name_evidence_ids", ()))})
                          for m in item.get("movements", ()))
        components = tuple(PreviewComponent(**{**c, "amount": _exact(c["amount"]),
                                               "tax_as_of": date.fromisoformat(c["tax_as_of"]) if c.get("tax_as_of") else None,
                                               "source_evidence_ids": tuple(c.get("source_evidence_ids", ()))})
                           for c in item.get("components", ()))
        dates = tuple(PreviewDate(date.fromisoformat(d["value"]) if d["value"] else None, d["meaning"], d.get("unknown_reason")) for d in item.get("dates", ()))
        evidence = tuple(PreviewEvidence(**e) for e in item.get("source_evidence", ()))
        warnings = tuple(PreviewIssue(**w) for w in item.get("warnings", ()))
        balance_checks = tuple(PreviewBalanceCheck(
            **{**check, "as_of": date.fromisoformat(check["as_of"]) if check.get("as_of") else None,
               "reported_amount": _exact(check.get("reported_amount")),
               "indexed_amount": _exact(check.get("indexed_amount")),
               "source_evidence": tuple(PreviewEvidence(**e) for e in check.get("source_evidence", ()))})
            for check in item.get("balance_checks", ()))
        conflicts = tuple(Conflict(ErrorCode(c["code"]), c["message"], c["candidate_id"], c.get("related_event_id")) for c in item.get("conflicts", ()))
        link_targets = tuple(LinkTarget(target["event_id"], target["kind"], date.fromisoformat(target["booking_date"]),
                                        _exact(target.get("amount")), target.get("currency"),
                                        tuple(target.get("account_ids", ())), target["reason"], target.get("description"))
                             for target in item.get("link_targets", ()))
        amounts = tuple((a[0], _exact(a[1]), a[2]) for a in item.get("amounts", ()))
        snapshot_raw = item.get("report_snapshot")
        snapshot = None
        if snapshot_raw:
            snapshot = PreviewReportSnapshot(
                snapshot_raw["snapshot_id"], snapshot_raw.get("depot_account_id"), snapshot_raw.get("depot_number"),
                date.fromisoformat(snapshot_raw["as_of"]) if snapshot_raw.get("as_of") else None,
                tuple(PreviewReportPosition(p.get("instrument_id"), p.get("security_id"), p.get("security_name"),
                                            _exact(p.get("quantity")), tuple(p.get("evidence_ids", ())),
                                            price=_exact(p.get("price")),
                                            price_currency=p.get("price_currency"),
                                            price_date=date.fromisoformat(p["price_date"]) if p.get("price_date") else None,
                                            custody_type=p.get("custody_type"),
                                            market_value=_exact(p.get("market_value")),
                                            market_value_currency=p.get("market_value_currency"),
                                            purchase_value=_exact(p.get("purchase_value")),
                                            purchase_value_currency=p.get("purchase_value_currency"),
                                            gain_loss=_exact(p.get("gain_loss")),
                                            gain_loss_currency=p.get("gain_loss_currency"),
                                            accrued_interest=_exact(p.get("accrued_interest")),
                                            accrued_interest_currency=p.get("accrued_interest_currency"),
                                            financial_evidence_ids=tuple(p.get("financial_evidence_ids", ())),
                                            financial_evidence=tuple(FieldEvidence(
                                                entry["field_name"], tuple(PreviewEvidence(**e) for e in entry.get("evidence", ()))
                                            ) for entry in p.get("financial_evidence", ())),
                                            security_identifier_type=p.get("security_identifier_type"),
                                            security_wkn=p.get("security_wkn"),
                                            entry_price=_exact(p.get("entry_price")),
                                            entry_price_currency=p.get("entry_price_currency"),
                                            parser_position_id=p.get("parser_position_id"))
                      for p in snapshot_raw.get("positions", ())),
                snapshot_raw["complete"], tuple(snapshot_raw.get("evidence_ids", ())),
                tuple(snapshot_raw.get("depot_suggestions", ())),
            )
        items.append(PreviewItem(**{**item, "movements": movements, "components": components, "dates": dates,
                                    "source_evidence": evidence, "warnings": warnings, "conflicts": conflicts,
                                    "balance_checks": balance_checks,
                                    "link_targets": link_targets,
                                    "amounts": amounts, "account_ids": tuple(item["account_ids"]),
                                    "instrument_ids": tuple(item["instrument_ids"]),
                                    "references": tuple(tuple(pair) for pair in item.get("references", ())),
                                    "counterparty_evidence_ids": tuple(item.get("counterparty_evidence_ids", ())),
                                    "purpose_evidence_ids": tuple(item.get("purpose_evidence_ids", ())),
                                    "report_snapshot": snapshot,
                                    "missing_fields": tuple(item.get("missing_fields", ())),
                                    "missing_codes": tuple(item.get("missing_codes", ())),
                                    "effective_dates": tuple(date.fromisoformat(d) if d else None for d in item["effective_dates"])}))
    documents = tuple(ImportDocumentResult(**{**d, "error_code": ErrorCode(d["error_code"]) if d["error_code"] else None,
                                              "warning_messages": tuple(d["warning_messages"]),
                                              "parser_issues": tuple(PreviewIssue(**issue) for issue in d.get("parser_issues", ())),
                                              "account_sections": tuple(PreviewAccountSection(**{
                                                  **section,
                                                  "opening_date": date.fromisoformat(section["opening_date"]) if section.get("opening_date") else None,
                                                  "opening_balance": _exact(section.get("opening_balance")),
                                                  "closing_date": date.fromisoformat(section["closing_date"]) if section.get("closing_date") else None,
                                                  "closing_balance": _exact(section.get("closing_balance")),
                                                  "previous_closing_date": date.fromisoformat(section["previous_closing_date"]) if section.get("previous_closing_date") else None,
                                                  "previous_closing_balance": _exact(section.get("previous_closing_balance")),
                                                  "account_suggestions": tuple(section.get("account_suggestions", ())),
                                                  "evidence_ids": tuple(section.get("evidence_ids", ())),
                                              }) for section in d.get("account_sections", ()))})
                      for d in raw.get("documents", ()))
    decisions = tuple(RecordedDecision(d["candidate_id"], d["candidate_revision"], d["preview_revision"], ConflictDecision(**d["decision"])) for d in raw.get("decisions", ()))
    return ImportPreview(raw["import_id"], revision if revision is not None else raw["revision"],
                         data_revision if data_revision is not None else raw["data_revision"], tuple(items), documents, decisions)
