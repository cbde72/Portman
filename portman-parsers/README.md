# portman-parsers

`portman-parsers` is the independent, versioned parser core for Portman. It
contains immutable DTOs, deterministic plugin selection, evidence tracking and
bank-independent financial validation. It has no dependency on Portman V09,
PDF Lab, GUI frameworks or persistence code.

## Version 0.72.1

- `chase.kontoauszug` (Version 1.2): Fehlt in den Steuerabzügen die Zeile Solidaritätszuschlag, meldet der Parser `CHASE_TAX_UNRECOGNIZED`, statt einen zu kleinen Abzug zu übernehmen.

## Version 0.72.0

- `chase.kontoauszug` (Version 1.1): Die Steuerabzüge einer Zinsgutschrift (Kapitalertragsteuer, Solidaritätszuschlag, Kirchensteuer) stehen als `TaxEvent` an der Zinsbuchung, mit Ertrag vor Steuern. Der gebuchte Betrag bleibt der gedruckte Nettobetrag. Nicht sicher lesbare Abzüge meldet `CHASE_TAX_UNRECOGNIZED`.

## Version 0.71.2

- `user.comdirect-ertraege`: Stammt die Depotkennung einer Steuermitteilung aus der Kundennummer, steht das im Attribut `depot_number_source` (`CUSTOMER_NUMBER`).

## Version 0.71.1

- `user.comdirect-ertraege`: Steuermitteilungen ohne Depotnummer verwenden die Kundennummer als Depotkennung, wie der Finanzreport.

## Version 0.71.0

Drei Ergänzungen aus der Prüfung nicht erkannter Belege:

- `miles-and-more.kreditkarte`: frühere Umsatzabrechnung der Deutschen Kreditbank AG (Lufthansa Card, belegt 2014 bis 2016),
  gleicher Handler `umsatzabrechnung`. Nummernfolge und Gesamtsumme werden geprüft; Einzahlungskonto und vollständige
  Kartennummer erscheinen nicht im Ergebnis.
- `renault.kontoauszug`: Auszug von 2014 („SALDO ALT/NEU“) samt Laufzeit und Zinssatz der Festgeldvereinbarung.
- `user.deka-quartalsbericht`: Umsatzzeilen mit 0,000 Anteilen melden `DEKA_TURNOVER_WITHOUT_SHARES` (`INFO`) statt
  `DEKA_TURNOVER_UNSUPPORTED`; Zeilen mit Anteilen bleiben gemeldet.

## Version 0.70.2

FNZ-Ausschüttung in Fremdwährung ohne Steuertabelle: Als belegter Kurs (`ExchangeRate`, `rate_type` `DEPOT_VALUATION`,
mit Datum und Fundstelle) gilt der Devisenkurs der Bestandszeile desselben Fonds im selben Auszug – nur bei genau einer
solchen Zeile, sonst bleibt der Kurs unbekannt.

## Version 0.70.1

FNZ-Ausschüttung in Fremdwährung: Kapitalertragsteuer, Solidaritätszuschlag und Kirchensteuer wie gedruckt in EUR (mit
Fundstelle), nicht mehr mit dem Devisenkurs in die Fondswährung umgerechnet. Der Gesamtabzug „abzgl. Steuern“ bleibt in
der Fondswährung; der Abgleich läuft über den gedruckten Devisenkurs.

## Version 0.70.0

Belegte Steuer 0, wenn der Beleg keinen Steuerabzug ausweist, die Deckung aber zeigt: ING-Verkauf mit Veräußerungsverlust
(in den Verrechnungstopf) oder mit Gewinn, den Verrechnungstöpfe und Sparer-Pauschbetrag vollständig decken; ING-Ertrag
„Die Gutschrift erfolgt steuerfrei“. Neuer Handler `fnz.finvesto/ertraegnisaufstellung` für die FNZ-Erträgnisaufstellung
ohne Vorabpauschale; Einzelzeilen (`itemized_tax_bases`) tragen `zero_tax_evidence_ids`, wenn Verlusttopf-Abbau und
Sparerpauschbetrag den Bruttoertrag vollständig decken oder ein Verkauf nur einen Verlust in den Topf stellt.
Kirchensteuer bleibt offen. 118 Handler.

## Version 0.69.4

ING-Dividenden-/Ertragsgutschrift: Deckt die angerechnete ausländische Quellensteuer („Auf Kapitalertrag angerechn. ausl.
QuSt“) die „Bemessungsgrundlage für KapSt vor QuSt“ vollständig und ist kein Steuerabzug ausgewiesen, sind KapSt und Soli
belegt 0 (Fundstellen: beide Zeilen); der Bruttoertrag folgt wie bisher aus dem Gesamtbetrag. Kirchensteuer bleibt offen.

## Version 0.69.3

Deka-Quartalsbericht/Jahresdepotauszug: Text vor dem ersten Unterdepotkopf einer Umsatzseite gehört zum vorigen
Unterdepot. Im Jahresdepotauszug 2013 stand die Bestandszeile eines Unterdepots oben auf der Folgeseite; die Stückzahl
blieb deshalb unbelegt.

## Version 0.69.2

ING-Kontoauszug (Extra-Konto): Die Abbuchungen „Kapitalertragsteuer“, „Solidaritätszuschlag“ und „Kirchensteuer“
(auch „… 2. Kontoinhaber“) auf den Zins tragen ihre Steuer als Steuerbestandteil. Nachträge der Verlustverrechnung
bleiben reine Geldbuchungen, weil ihre Aufteilung nur im Verlustverrechnungsbeleg steht.

## Version 0.69.1

comdirect-Steuerkorrektur Vorjahr („Ermittelte Differenz Steuerbemessungsgrundlage“): Die ermittelte Differenz wird
als Bemessungsgrundlage geliefert, Stichtag und Steuerjahr folgen dem Belegdatum. Bisher stand dort die
nachfolgende Bemessungsgrundlage 0,00.

## Version 0.69.0

comdirect P8: bei Dividendengutschriften und Stornos ausdrücklich als vom Emittenten einbehalten ausgewiesene KapESt
und Soli bleiben getrennte Steuerdetails und zählen nicht als comdirect-Steuern. Die Bruttoeinnahme wird aus belegtem
Brutto oder Nettogutschrift plus Emittentensteuer gebildet; Stornos erhalten das Gegenzeichen.

## Version 0.68.0

Neues Plugin `miles-and-more.kreditkarte`: monatliche Umsatzabrechnung der Miles & More Credit Card. Liefert das
Kartenkonto (`CREDIT_CARD`, nur maskierte Kartennummer), Umsätze als tatsächliche Geldbewegungen mit Buchungsdatum,
EUR-Betrag, Fremdwährungsbetrag und Kurs, Auslandseinsatzentgelt als Teil des Fremdwährungsumsatzes, Saldoübertrag,
Saldo und Abrechnungsbetrag (Einzug vom Referenzkonto bzw. Guthabenvortrag). 116 Handler, 96 `IMPLEMENTED`.

## Version 0.63.0

Neue comdirect-Zuordnungen für Hauptversammlungseinladungen und Jahressteuerbescheinigungen.
Einladungstermine sind `MEETING_INFORMATION` ohne Geld- oder Stückbewegung; sie sind
kein nachgewiesenes Ausstellungsdatum. Bei Steuerbescheinigungen bleiben Dokumentdatum
und Steuerjahr getrennt. Dieser Handler ist `PARTIAL`: Er ordnet den Beleg zu,
liest aber noch keine Jahressummen oder Steuerbeträge und meldet das ausdrücklich.
Unterschiedliche Datums-/Steuerjahresangaben bleiben unbekannt und erhalten einen Hinweis.

FNZ-Konto-flex-Auszüge unterstützen zeilenweise getrennte IBAN-Gruppen und getrennte
Euro-/Centteile der Salden. Originalfundstellen und Saldenabgleich bleiben erhalten.
Umsatzabrechnungen liefern außerdem eine eigene semantische Buchungsdatumsfundstelle
für die bereits gelesenen Vorgänge; Beträge und Buchungswirkung bleiben unverändert.
comdirect-Kosteninformationen liefern das Ausstellungsdatum aus dem expliziten
Datum-/Uhrzeitkopf, sofern vorhandene Seitenfußdaten damit übereinstimmen.
Finanzreports liefern ihren Berichtsdatum-Beleg auch ohne Depot-Snapshot.
Zusätzlich werden FNZ-Kosteninformationen (Ex-post aggregiert), FNZ-Erträgnisaufstellungen,
ING-Verlustverrechnungs-Zusatzbelege und Baader-Rechnungsabschlüsse als Informationsbelege
mit Datum beziehungsweise Zeitraum erkannt (`PARTIAL`, noch keine Betragsauswertung).
ING-Hauptversammlungsmitteilungen liefern den Veranstaltungstermin ohne Buchungswirkung.
Weitere Informationsbelege: Baader-Übernahme-/Abfindungsangebote (Wertpapier-Avise)
und comdirect-Verwahrentgelt Xetra Gold (`PARTIAL`, keine Auswertung der Beträge),
sowie Deka-AGB-/Preisinformationen mit ausdrücklich belegtem Wirksamkeitsdatum.
comdirect-Hauptversammlungseinladungen unterstützen auch den Titel „Ordentliche
Hauptversammlung“; Record Date und Anmeldefrist bleiben vom Veranstaltungstermin getrennt.
Ertragsthesaurierungen verknüpfen ihren Vorgangstag explizit mit der Zuflussfundstelle.
Renault-Jahressteuerbescheinigungen liefern zusätzlich Dokumentdatum und getrenntes
Steuerjahr (`PARTIAL`, keine Beträge). Neue ING-Typen: Aktivierung ING Bargeld,
Order-Löschungsmitteilung und Entgeltaufstellung (`PARTIAL` für die Beträge).
Deka-Vertragsbedingungen ohne gedrucktes Datum bleiben beim Jahr offen. pbb-
Einlagensicherungsanschreiben liefern ihr belegtes Ausstellungsdatum.

Textvorbereitung 7.3.5 bewertet einzelne Textzeilen anhand ihrer eigenen Fehler.
Seitenweite Warnungen bleiben erhalten; wiederholte Glyphen werden weiterhin an
betroffenen Zeilen markiert. Saubere Datumszeilen erben keine fremden Glyphenwarnungen.
FNZ-Depotbestandsübersichten mit datiertem Uhrzeitkopf werden ebenfalls zugeordnet
(`PARTIAL`: Datum und Typ, noch keine Bestandswerte). Der Kopfstichtag wird vom
Kursdatum einzelner Wertpapiere getrennt.
115 Handler: 92 `IMPLEMENTED`, 20 `PARTIAL`, drei `METADATA_ONLY` (D5: + Deka-Ertragsabrechnung im Depot-Tagesauszug). Schema 1.29.0 unverändert.

Weitere Informationsbelegklassen (13.12.2026): comdirect-Fondsfusion und
Ausführungsbestätigung, Bank-of-Scotland-Zins-/Kundeninformationen und
Festgelderöffnung/-schließung, Baader-Zins-/Service-/Kapitalmaßnahmenhinweise,
ING-Orderbestätigungen, Deka-Depot-Tagesauszüge und Kundeninformationen,
FNZ-Depotinformationen/-Fondsmitteilungen, pbb-Festgeldbestätigungen und Renault-
Umsatzübersichten. Die neuen finanziellen Belegklassen sind `PARTIAL`: nur
Klassifikation und belegtes Datum, ohne Beträge, Bestände oder Buchungen.
Gedruckte Briefmonate liefern `document_year` mit Fundstelle; ein unbekannter Tag
wird nicht ergänzt. Bestätigung einer Orderanlage ist keine ausgeführte Order.

Weitere Datumsnachweise: Baader-Anschaffungskostenhinweise verknüpfen ihren vorhandenen
Vorgangstag mit einer Fundstelle. Bei Informationsberichten bleiben vollständiger Zeitraum
und einzelnes Berichtsende getrennte Belegrollen, auch über Jahresgrenzen. comdirect-
Handelsbelege belegen ein eindeutiges beschriftetes Dokumentdatum unabhängig von Geschäftstag
und Valuta (einschließlich PP-Variante). Ältere Kosteninformationen ohne Uhrzeitkopf brauchen
einen übereinstimmenden datierten Seitenfuß als Bestätigung des einfachen Kopfdatums.

## Version 0.15.0

Version `0.15.0` (order 4.34) makes FNZ/finvesto turnover statements bookable for consumers. Every turnover carries its
"Ref. Nr." as recognized `bank_reference` with evidence. New optional contract fields: `CashMovement.settlement_route`
(`EXTERNAL_TRANSFER`, `REINVESTMENT`, `ACCOUNT`, else unknown; evidence required) and
`FinancialEvent.related_bank_reference` (reference of a counterpart event named in the document; evidence required).
FNZ purchases paid "aus Überweisung" carry `EXTERNAL_TRANSFER` and the purpose "vermögenswirksame Leistungen" when
printed; distribution and reinvestment reference each other (`REINVESTMENT`), and a missing, one-sided or amount-mismatched
link is an `FNZ_REINVESTMENT_LINK` error. The fee table (amount / open claim / charged) books only the charged amount
as `INCLUDED_IN_SETTLEMENT`; an open claim is an `INFORMATIONAL` fee plus warning `FNZ_FEE_OPEN`, a sum mismatch is
`FNZ_FEE_TABLE_MISMATCH`. The FX margin "im Devisenkurs enthalten" is an `INFORMATIONAL` fee and never deducted. New
handler `kontoauszug` for "finvesto Konto flex" statements: account with IBAN, opening/closing balance; statements with
booking lines abort until a real layout is verified. Cash stays `EXPECTED`. The allowlist holds 46 handlers.
Schema `1.18.0` (1.17.0 payloads get unknown defaults), API `0.16`.

## Version 0.14.1

Version `0.14.1` makes the ING `girokontoauszug` evidence field `booking` cover the whole booking block (booking line, value-date line and continuation lines), as the comdirect Finanzreport does, so consumers keep the complete original booking text. Schema `1.17.0`, API `0.15` unchanged.

## Version 0.14.0

Version `0.14.0` (order 4.30) adds the ING handler `girokontoauszug`: account (IBAN, number, type GIRO), opening and closing balance, and one `CASH_BOOKING` with status `ACTUAL`, booking date, value date and full booking text per statement row. Securities rows carry the ISIN and the "WP-ABRECHNUNG" number as recognized reference. A footnote digit attached to an amount is split off only when the statement explains the footnote. The allowlist holds 45 handlers. Schema `1.17.0`, API `0.15` unchanged.

## Version 0.13.0

Version `0.13.0` (order 4.29) adds the optional `DepotPosition.security_wkn`: a six-character WKN with its own evidence, given in addition to an ISIN `security_id` when the document names both; a WKN contradicting a WKN `security_id` is rejected. ING `jahresdepotauszug` and Baader depot statements fill it from the position line. Schema `1.17.0` (1.16.0 normalizes to an unknown `security_wkn`), API `0.15`.

## Version 0.12.2

Version `0.12.2` marks a reconciled ING `jahresdepotauszug` as `DepotSnapshot.completeness = COMPLETE` (evidence: the "Gesamtkurswert" line plus "Anzahl Posten" when shown). It requires an exact match of total and position sum, matching page carries and position count, and no unrecognised position-like line; otherwise completeness stays unknown and an unrecognised line is reported as `ING_POSITIONSZEILE_UNERKANNT` warning with evidence. No events are created. Schema `1.16.0`, API `0.14` unchanged.

## Version 0.12.1

Version `0.12.1` removes the hard-coded Baader dividend-reversal table (one verified document with its process number, references, ISIN and amounts). A Baader reversal now always parses as `REVERSAL` with the reversed cash amount and the evidenced quantity in `reversal_details`; because the reversal document names no reference of the original, `reversal_of_event_id` stays empty instead of being guessed. Unverified reversals are no longer rejected. The regression test uses synthetic values only. Schema `1.16.0`, API `0.14` unchanged.

## Version 0.12.0

Version `0.12.0` (order 4.24) adds `FinancialEvent.transfer_details` (`SecurityTransferDetails`): direction (`TransferDirection.INBOUND`/`OUTBOUND`), source and target depot reference, ISIN, unsigned quantity, transfer date and reference, each optional with its own evidence. A counterpart the document does not name stays unknown; direction is never derived from the sign, and a security movement contradicting an evidenced direction is rejected. Baader `depotuebertrag` fills direction from the document title and its own depot as target (inbound) or source (outbound). Whether a one-sided transfer is booked is the consumer's decision. Schema `1.16.0` (1.15.0 normalizes to `transfer_details: null`), API `0.14`.

## Version 0.11.2

Version `0.11.2` (order 4.26) reads "Zahltag" on Baader dividend and advance-tax notices as the tax accrual: `TaxEvent.accrual_date` and `tax_year` (year of the accrual) with their own evidence. Without "Zahltag" an advance tax keeps the tax year unknown (dividends keep the former value-date year). Baader tax events no longer set `booking_date` to the value date; the notice states no booking day and the payment stays `EXPECTED`. Local read-only check: 9 advance-tax and 49 dividend notices, all with evidenced tax year and accrual, tax year unchanged. Schema `1.15.0`, API `0.13` unchanged.

## Version 0.11.1

Version `0.11.1` fills `DepotSnapshot.completeness` (order 4.25) for comdirect Finanzreport, Deka quarterly report and Baader quarterly/annual depot statements: `COMPLETE` with the depot total line as evidence, only when the stated total equals the exact sum of the position values (and, for comdirect, no position row stayed unrecognized); otherwise unknown. Local read-only corpus check: comdirect 183/183, Deka 35/35, Baader 13/13 snapshots complete. Schema `1.15.0`, API `0.13` unchanged.

## Version 0.11.0

Version `0.11.0` extends the contract for parser orders 4.23, 4.25 and 4.26 (additive; schema `1.15.0`, API `0.13`; `1.14.0` and older stay readable via `normalize_result_payload`):

- `CashStatus.UNKNOWN`: the payment semantics cannot be determined from the document. `ACTUAL` only for an executed account booking; settlements, expected credits, reinvestments and settlement forecasts stay `EXPECTED`; unknown is never implicitly `ACTUAL`. `CashMovement` additionally carries `status_evidence_ids`, `booking_date`/`value_date` (each `UNKNOWN` or a date with its own evidence). Existing handlers are unchanged (no handler emits `UNKNOWN` yet).
- `DepotSnapshot.completeness` (`FieldValue[SnapshotCompleteness]`: `COMPLETE`/`INCOMPLETE`, otherwise unknown): whether the document claims the complete depot list on the reporting date. A claim requires evidence; only `COMPLETE` makes a missing position interpretable as absent. Existing handlers leave it unknown.
- `TaxComponent.evidence_ids`: evidence per tax kind. Baader dividend/advance-tax notices set it per component.

Order 4.24 (Baader depot transfer: source/target depot) is inventoried only; see `docs/PARSERAUFTRAG_STATUS.md`.

## Version 0.10.9

Version `0.10.9` recognizes comdirect tax notices "Steuerliche Behandlung: Einlösung" as handler `einloesung_steuer` (a tax notice without cash or quantity movements; until 0.10.8 they were read as a second redemption with a quantity movement). Tax notices now carry `TaxEvent.value_date` from "Die Gutschrift/Belastung erfolgt mit Valuta …". Tax values are read from the main block only; the appendix "Hinweise zur Ermittlung der Steuerbemessungsgrundlage" no longer makes an older notice look like the new layout (local check of 354 notices: taxable amount known 349 instead of 292, all control sums consistent). The allowlist holds 44 handlers. Schema `1.14.0`, API `0.12` unchanged.

## Version 0.10.8

Version `0.10.8` reads the complete comdirect tax notice (layout survey of 357 local notices): `TaxEvent.gross_income` ("Zu Ihren Gunsten vor Steuern"), `assessment_basis` ("Steuerbemessungsgrundlage vor Verlustverrechnung" or the single basis of the older layout), `exemption_order_used` ("in Anspruch genommener Freistellungsauftrag"), `taxable_amount` ("nach Verlustverrechnung"; in the older layout without exemption/loss lines the single basis; otherwise not found), `actually_withheld_tax` ("abgeführte Steuern"), `partial_exemption_rate` ("Teilfreistellung (30%)") and the new `TaxEvent.year_state` (`TaxYearState`: cumulative values before/after the notice – withheld taxes, offsetting balances, available exemption order; evidence `tax_year_state`; no state when the table is not unambiguous). The loss pattern no longer matches "vor Verlustverrechnung". Without another stated year the table year is the tax year (fictional sale ‹Datum›). Advance-tax carryforwards keep using the basis before exemption. Finanzreport references whose last digits wrap into the next line ("WHOCT/12098" + "7") are joined (14 of 501 local reports affected, no other change). Schema `1.14.0` (additive; `1.13.0` stays readable), API `0.12` unchanged.

## Version 0.10.7

Version `0.10.7` takes the comdirect tax notice phrase "Steuerliche Behandlung: … vom TT.MM.JJJJ" as `TaxEvent.accrual_date` (with evidence `tax_accrual_date`, and the tax year derived from it) when no explicit "steuerlicher Zufluss"/"Zuflussdatum" is stated. The credit value date is not used as accrual date.

## Version 0.10.6

Version `0.10.6` reads the comdirect dividend/income reversal phrase "Storno unserer Gutschrift vom TT.MM.JJJJ" as `reversal_details.original_business_date` with evidence (date of the original credit, not its booking date). No other behaviour changes.

## Version 0.10.5

Version `0.10.5` adds the comdirect handler `verkauf_investmentfonds_steuer` for tax
notices on fund sales: fictional sales of the 2018 investment tax reform, fictional
sales after tax-neutral mergers, real fund sale tax notices and their reversals. They
are `TAX_NOTICE` events without cash or quantity movements; the tax kind is
`FICTIONAL_SALE`, `SALE` or the matching `_REVERSAL`, with the evidenced (deferred)
tax base. Such documents were previously picked up by the Portfolio Performance sale
handler as a sale with a quantity movement. The allowlist now holds 43 handlers.
API `0.12` and schema `1.13.0` are unchanged.

## Version 0.10.4

Version `0.10.4` delivers the 15-digit card reference as a recognized
`bank_reference` and the booking text as `purpose` for comdirect credit card
sections in the 2012–2014 column layout. The operation line and the reference
line are not part of the purpose; recognized foreign amount and rate lines stay
structured. API `0.12` and schema `1.13.0` are unchanged.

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
