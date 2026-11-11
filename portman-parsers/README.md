# portman-parsers

`portman-parsers` is the independent, versioned parser core for Portman. It
contains immutable DTOs, deterministic plugin selection, evidence tracking and
bank-independent financial validation. It has no dependency on Portman V09,
PDF Lab, GUI frameworks or persistence code.

## Version 0.10.3

Version `0.10.3` reads all comdirect Finanzreport layouts 2007–2026: evidence
excerpts across page breaks are recorded per page without page frame lines,
amounts glued to the counterparty text and date lines inside booking text are
handled, account/card headings only start a section at a real section head,
one-line depot holdings (2008–2013) become snapshots, and card overview balances
come from the account overview. API `0.12` and schema `1.13.0` are unchanged.

## Version 0.10.2

Version `0.10.2` completes the evidence-linked `AccountSection` contract for
financial reports. Repeated account/card identities are merged, cash movements
and balance checks link to one section, and unconsumed amount lines or unknown
sections remain explicit issues. Legacy schemas remain readable through the
current schema adapter.

## Version 0.8.8

Version `0.8.8` adds source-linked purchase value, gain/loss and accrued interest
to comdirect depot positions, and recognizes the Finanzreport 2017 WKN-only
layout and overview total. Unrecognized depot contents now produce an explicit
issue. The API is `0.10` and result schema `1.10.0`; schemas `1.5.0` through
`1.9.0` remain readable with unknown defaults for new fields.

Earlier `0.8.6` work added separate evidence references for tax year, accrual
date, and explicitly consumed exemption-order amounts. Comdirect accepts a tax
year only from an explicit tax-year label or explicitly labeled tax accrual
date. A generic `Freistellungsauftrag` amount is not treated as consumption. It
also preserves explicit date meaning and evidence for payment rows and reports
dividend-reversal matching facts in `ReversalDetails`; reversal cash and tax
corrections stay separate.

## Version 0.8.0

Version `0.8.0` changes the public DTO/API contract to `0.7` and the serialized
result schema to `1.7.0`. `FinancialEvent.exchange_rates` carries explicit
currency pairs and direction (`1 base_currency = rate quote_currency`), with
optional rate date/type and evidence. Events also expose independently sourced
`counterparty` and `purpose` strings, each with its own evidence identifiers.
`ExchangeRate.from_dict` restores the exact decimal, date, and evidence IDs from
the JSON-compatible DTO shape; JSON floats are rejected to avoid precision loss.
Unknown values remain `MissingValue.UNKNOWN`; the parser does not infer these
fields from surrounding text or identifiers. The Bank of Scotland statement
handler currently extracts only explicitly labeled counterparty/purpose values
and explicitly directed rates from the same booking row.

Result payloads with schemas `1.5.0` and `1.6.0` remain readable through
`normalize_result_payload`, which supplies unknown/empty defaults and returns
the current schema shape. Existing unstructured `SecurityTrade.exchange_rate`
values are not silently converted into directed `ExchangeRate` entries.

## Version 0.7.1

Version `0.7.1` adds a separate legacy parser path for historical comdirect
Finanzreports whose account tables contain account numbers instead of IBANs.
It supports both split and compacted PDF text layouts while leaving the parser
path for newer IBAN-based reports unchanged. API and serialized result schema
contracts are unchanged from version `0.7.0`.

## Version 0.7.0

Version `0.7.0` packages the parser functionality developed through commit
`bdc8eb82ea2bd68a760f62716546e898a30023a6`. The public DTO/API contract remains
`0.6` and the serialized result schema remains `1.6.0`; this release adds and
hardens parser implementations without changing those contracts.

The fixed allowlist contains 42 handlers. The following 35 handlers are
executable:

- comdirect: nine security/tax document handlers, the Finanzreport handler and
  nine Portfolio Performance-informed handlers;
- Baader: quarterly and annual depot statements, dividends, advance tax,
  depot transfers and security settlements;
- ING: dividends, purchases, sales, advance tax, tax settlement and annual
  depot statements;
- Deka: quarterly reports and annual depot statements through the combined
  `quartalsbericht` handler;
- FNZ/finvesto: turnover statements and depot statements;
- Bank of Scotland: account statements.

Executable means that a concrete parser is registered and covered by package
tests. It is not a blanket guarantee for every historical layout. Parsers keep
unknown values explicit, validate evidence and reconciliation where supported,
and return issues or reject unsafe input rather than inventing values. Renault's
six handlers and the generic account-statement handler remain metadata-only.
`pbb_direkt` and `baader_krypto` remain explicitly blocked.

Notable 0.7.0 changes include executable Baader, ING and Deka plugins, stricter
FNZ evidence and tax handling, and comdirect improvements for security identity,
quantities, fees, damaged-font documents and historical Finanzreports. Baader
layout extraction uses `pypdf` layout mode and may use the optional PDFium
fallback for damaged text. The synthetic fallback test is covered; validation
with authorized real damaged Baader PDFs remains outstanding.

Positive cash amounts are inflows and negative amounts are outflows. Tax and
cost amounts are unsigned components and have no cash effect unless they
explicitly reference a `CashMovement`. Holdings snapshots never create
synthetic security transactions, and unknown settlement accounts remain
unknown. MiFID disclosures remain cash-neutral.

## Dependencies and tests

PDF text extraction uses `pypdf>=6,<7`. Rule profiles use `PyYAML>=6,<7`.
`pypdfium2>=4,<6` is an optional extra for fallback extraction; no OCR engine is
a mandatory runtime dependency.

```powershell
python -m pip install -e ".[test]"
python -m pytest
```

## Optional rule profiles

The optional profile API does not change the normal registry or parser
implementations:

```python
from portman_parsers.rules import ProfileStore, RuleEngine, RuleMode

standard_result = registry.parse(document, detection)
store = ProfileStore()
profile = store.active(detection.plugin_id, detection.handler_id,
                       detection.document_type, "annotated",
                       detection.plugin_version)
extended = RuleEngine().apply(standard_result, document.text, profile,
                              RuleMode.EXTENDED)
```

`STANDARD` returns the original immutable parser result. `EXTENDED` produces
explicit field decisions alongside that result and never silently mutates the
public DTOs. Profiles are validated YAML with a SHA-256 hash, known rule types,
known merge strategies and bounded regular expressions.
