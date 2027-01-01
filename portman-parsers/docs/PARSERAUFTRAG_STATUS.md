# Parserauftrag – Bearbeitungsstand

## 0.72.1 (1. Januar 2027) – Chase: unvollständige Steuerabzüge melden

- Chase druckt Kapitalertragsteuer und Solidaritätszuschlag immer, auch mit 0,00 €. Fehlt eine der beiden Zeilen, meldet der
  Parser `CHASE_TAX_UNRECOGNIZED`; vorher galt ein Auszug ohne Solidaritätszuschlag als vollständig gelesen.

## 0.72.0 (1. Januar 2027) – Chase: Steuerabzüge der Zinsgutschrift

- Chase schreibt Zinsen netto gut und druckt die Abzüge nur als Folgezeilen der Buchung. Sie werden jetzt als Steuerbestandteile
  der Zinsbuchung gelesen; Ertrag vor Steuern = Gutschrift + Abzüge. Buchungskennung, Betrag und Verwendungszweck bleiben
  unverändert, sodass schon importierte Auszüge per Nachauswertung ergänzt werden können.
- Unbekannte, doppelte oder unlesbare Steuerzeilen werden nicht geraten, sondern als `CHASE_TAX_UNRECOGNIZED` gemeldet.

## 0.71.2 (31. Dezember 2026) – comdirect: Herkunft der Depotkennung

- Die Kundennummer gilt für alle Depots eines Kunden. Das Attribut `depot_number_source` = `CUSTOMER_NUMBER` macht das für
  die aufrufende Anwendung erkennbar; alle übrigen Ergebnisse bleiben unverändert.

## 0.71.1 (30. Dezember 2026) – comdirect: Depot einer Steuermitteilung ohne Depotnummer

- Änderung des Freistellungsauftrags, Steuerkorrektur und einzelne Ausschüttungen von 2017 nennen keine Depotnummer. Die
  Kundennummer im Kopf ist dann die Depotkennung, wie im Finanzreport. Mitteilungen mit Depotnummer bleiben unverändert.

## 0.71.0 (26. Dezember 2026) – ältere Kreditkarten- und Festgeldauszüge

- Miles & More (Plugin 1.1): Abrechnung der Deutschen Kreditbank AG. H = Gutschrift, S = Belastung; Buchungsdatum aus der
  zweiten Zeile, Zinsen/Steuern/Einzahlungen mit ihrem einzigen Datum. Der Saldovortrag gilt ab Beginn des
  Abrechnungszeitraums, der Endsaldo ab dem letzten enthaltenen Buchungstag. Neue Hinweise `MILESMORE_POSITIONS_INCOMPLETE`
  und `MILESMORE_NET_GROSS_DIFFERENCE`. Fremdwährungszeilen sind nicht belegt: gebucht wird der Bruttobetrag mit Hinweis.
- Renault (Plugin 2.6): Layout C mit Salden ohne Datum; der Endsaldo gilt zum Auszugsdatum, der Anfangssaldo ohne Datum.
- Deka (Plugin 1.8): „Thesaurierung / Kauf aus Ertrag“ mit 0,000 Anteilen als Information.
- Vergleich über 3.113 Belege: nur die fünf betroffenen Ergebnisse geändert. Unverändert offen: ein comdirect-Finanzreport
  mit einer Visa-Gutschrift, die im gedruckten Saldo nicht enthalten ist (Sperre richtig), und zwei Verkaufsprospekte.

## 0.70.2 (19. Dezember 2026) – FNZ: Devisenkurs einer Ausschüttung ohne Steuertabelle

- Nutzerentscheidung „Kurs vom Beleg“: Ohne Steuertabelle druckt FNZ keinen Ausschüttungskurs. Dann liefert der Parser den
  Devisenkurs der Bestandszeile desselben Fonds (Bewertung zum Kursdatum der Wiederanlage) als `ExchangeRate` mit
  `rate_type="DEPOT_VALUATION"`; bei mehreren Zeilen des Fonds bleibt er unbekannt.
- Test: `test_dividend_without_tax_table_uses_printed_valuation_rate_of_the_same_fund_0_70_2`.

## 0.70.1 (19. Dezember 2026) – FNZ: Steuern einer Fremdwährungsausschüttung in EUR laut Beleg

Plugin `fnz.finvesto`, Umsatzabrechnung mit Steuertabelle „Kapitalertragsteuer … Devisenkurs abzgl. Steuern“: Die
Steuerarten stehen auf dem Beleg in EUR und werden jetzt so übernommen (bisher × Devisenkurs, auf Cent gerundet, in der
Fondswährung). `actually_withheld_tax` und die Währung des Steuerereignisses bleiben in der Fondswährung; der Abgleich
EUR × Devisenkurs gegen „abzgl. Steuern“ erlaubt je Steuerart einen Cent Rundung (Nutzerentscheidung 19.12.2026).
Test `test_foreign_currency_tax_components_reconcile_to_documented_total` angepasst.

## 0.70.0 (19. Dezember 2026) – Steuer 0 aus belegter Deckung (ING-Verkauf, ING steuerfrei, FNZ-Einzelzeilen)

- `user.ing-wertpapiere`, Verkauf ohne Steuerzeile: KapSt und Soli belegt 0, wenn genau ein Veräußerungsverlust mit
  Verrechnungstopf-Zeile ausgewiesen ist oder der steuerpflichtige Gewinn durch Verrechnungstöpfe und Sparer-Pauschbetrag
  (ING druckt diesen beim Verkauf ohne Vorzeichen) genau gedeckt ist. Teildeckung, fehlende Topfzeile oder eine
  Bemessungsgrundlage bleiben unbekannt.
- `user.ing-wertpapiere`, Ertrag mit genau einem „Die Gutschrift erfolgt steuerfrei“: KapSt und Soli belegt 0.
- `fnz.finvesto`: neuer Handler `ertraegnisaufstellung` (Erträgnisaufstellung mit „Aufstellung der steuerrelevanten
  Umsätze“, ohne Vorabpauschalen-Position; bisher `ertraegnisaufstellung_information`), liefert Freistellungstabelle und
  `itemized_tax_bases`. Die Steuerspalten einer Zeile gelten nicht als Nachweis (eine Fondsliquidation mit Steuerabzug
  zeigt sie leer); `zero_tax_evidence_ids` nur bei vollständiger Deckung durch „Abbau VVT …“ und „Inanspruchnahme …
  Sparerpauschbetrag“ (Betrag vor oder hinter der Bezeichnung) bzw. reinem „Aufbau VVT …“ eines Verkaufs.
  „Fondsliquidation Verkauf“ begrenzt nur den Abschnitt; ISIN-Zeile auch ohne Wertpapiernamen; Hinweistext gehört zu
  keiner Zeile. Allowlist 117 → 118.
- Tests `…_0_70_0`; Probe an echten ING- und FNZ-Belegen nur lesend.

## 0.69.4 (19. Dezember 2026) – ING: Steuer 0 bei vollständig angerechneter Quellensteuer

Plugin `user.ing-wertpapiere`, Dividenden-/Ertragsgutschrift: ING druckt keine Steuerzeile, wenn Sparer-Pauschbetrag und
Verrechnungstopf ausländischer Quellensteuer die Steuer vollständig decken. Ist „Bemessungsgrundlage für KapSt vor QuSt“
gleich „Auf Kapitalertrag angerechn. ausl. QuSt“ (> 0) und kein Steuerabzug ausgewiesen, gelten KapSt und Soli als
belegt 0 (Fundstellen: beide Zeilen); bisher blieben Steuer und Bruttoertrag unbekannt. Teilweise Anrechnung bleibt
unbekannt (keine erfundene 0, wie 4.43). API/Schema unverändert. Tests `…_0_69_4` (Fall ohne Korrektur rot); Probe an
drei echten Belegen (nur lesend).

## 0.69.3 (19. Dezember 2026) – Deka: Bestandszeile vor dem nächsten Unterdepotkopf

Plugin `user.deka-quartalsbericht`: Auf einer Umsatzseite mit Unterdepotköpfen wird der Text vor dem ersten Kopf dem
vorigen Unterdepot zugeordnet (bisher nur bei Seiten ganz ohne Kopf). Damit ist die Stückzahl im Jahresdepotauszug
2013 belegt (vorher `DEKA_QUANTITY_UNVERIFIED`). API/Schema unverändert. Test
`test_stock_line_before_next_subdepot_header_belongs_to_previous_subdepot_0_69_3`; Probe am echten Beleg (nur lesend).

## 0.69.2 (19. Dezember 2026) – ING-Kontoauszug: Zinssteuern als Steuerbestandteil

Handler Girokontoauszug (auch Extra-Konto): Abbuchungen „Kapitalertragsteuer“, „Solidaritätszuschlag“,
„Kirchensteuer“ (auch „… 2. Kontoinhaber“, je Inhaber eine Zeile) erhalten ein `TaxEvent` `TAX_CHARGE` mit dem
Betrag als `CAPITAL_GAINS_TAX`/`SOLIDARITY_SURCHARGE`/`CHURCH_TAX` und `actually_withheld_tax`. Zeilen
„… Nachtr. Verlustverrechnung“ bleiben ohne Steuerbestandteil (Aufteilung nur im Verlustverrechnungsbeleg). API/Schema
unverändert. Tests in `test_ing_giro.py` (Extra-Konto-Jahresauszug, `…_0_69_2`); Probe an drei echten
Extra-Konto-Jahresauszügen (nur lesend).

## 0.69.1 (19. Dezember 2026) – comdirect-Steuerkorrektur: ermittelte Differenz

Handler `steuerkorrektur`: Die „Ermittelte Differenz Steuerbemessungsgrundlage“ ist die Änderung der
Bemessungsgrundlage, die comdirect in die Verrechnungstöpfe des laufenden Jahres bucht. Sie wird jetzt als
`assessment_basis` geliefert (bisher die nachfolgende Steuerbemessungsgrundlage 0,00); `accrual_date` und Steuerjahr
folgen dem Belegdatum, `taxable_amount` bleibt unbekannt. API/Schema unverändert. Test
`test_prior_year_tax_correction_delivers_difference_as_assessment_basis_0_69_1`; Probe an zwei echten Belegen
(−0,85 und −1,38, nur lesend). Bekannt: drei Fehlschläge in `test_comdirect_tax_certificate.py` bestehen schon vor
dieser Änderung.

## 0.69.0 (16. Dezember 2026) – comdirect DIV.CASH: Emittentensteuern getrennt

P8: Dividendengutschriften und Stornos lesen KapESt und Solidaritätszuschlag, wenn der Beleg sie ausdrücklich als
„bereits durch den Emittenten einbehalten“ kennzeichnet, als eigene `ISSUER_WITHHELD_*`-Komponenten. Diese Werte werden
nicht als comdirect-KapESt/Soli ausgegeben. Die Bruttoeinnahme wird aus belegtem Brutto oder aus Nettogutschrift plus
Emittentensteuern abgeleitet; bei Stornos mit umgekehrtem Vorzeichen. API/Schema bleiben unverändert.

## 0.68.0 (14. Dezember 2026) – Miles & More Kreditkarten-Umsatzabrechnung

Neues Plugin `miles-and-more.kreditkarte` (Gruppe „Miles & More“, Plugin 1.0, Handler `umsatzabrechnung`, IMPLEMENTED;
116 Handler, 96 IMPLEMENTED; API/Schema unverändert). Baut auf 0.67.1 (FNZ-Bruttoertrag) und 0.67.0 (Bank of Scotland/pbb) auf.

- Erkennung: „Miles & More … Credit Card (Kreditkarte)“, Titel „Umsatzabrechnung“ und Kopfzeile „Abrechnungsdatum …
  Kreditkartennummer Seite“.
- Kartenkonto: `CREDIT_CARD`, Kontonummer nur maskiert (`XXXX XXXX XXXX 1234`, letzte vier Ziffern), Kennung aus der
  maskierten Nummer; die Kartennummer muss auf allen Seiten gleich und Luhn-gültig sein, sonst bleibt sie unbekannt
  (`MILESMORE_CARD_NUMBER_UNRECOGNIZED`). Volle Kartennummer, Servicekarten- und Kundennummer erscheinen in keinem Feld
  und keiner Fundstelle (Kopffundstellen sind gekürzte Auszüge). Bank laut „Kartenausgebende Bank“, Produktname,
  Währung EUR, Attribute `statement_date`, `monthly_limit` (Verfügungsrahmen).
- Umsätze als tatsächliche Geldbewegungen (`ACTUAL`): Betrag in EUR, Buchungsdatum (erste Datumsspalte) als
  `booking_date` und Vorgangsdatum. Das Belegdatum (Kaufdatum) steht nur in der Fundstelle; eine Wertstellung druckt der
  Beleg nicht (bleibt unbekannt). Fremdwährung: Originalbetrag/-währung und Kurs (1 EUR = Kurs Fremdwährung), Prüfung
  Fremdbetrag ÷ Kurs = EUR-Betrag (`MILESMORE_FX_MISMATCH`). Mehrzeilige Unternehmensangaben werden zusammengeführt,
  Meilenzeilen sind keine Geldbewegung.
- Arten: Kartenumsatz `CASH_BOOKING`/`CARD_PAYMENT` (auch Gutschriften des Händlers), „ÜBERWEISUNG“ `TRANSFER`,
  Kartenpreis und Gutschrift `FEE_DEBIT`/`FEE_REFUND` mit Entgeltereignis, Zinsgutschrift, Kapitalertragsteuer/Soli/
  KiSt mit Steuerereignis. Das Auslandseinsatzentgelt steht ohne eigene Datumsspalten unter dem Fremdwährungsumsatz:
  zweite Geldbewegung desselben Vorgangs (`foreign_transaction_fee`), eigenes Buchungsdatum unbekannt. Ohne
  vorstehenden Fremdwährungsumsatz → Vorgang ohne Datum, `MILESMORE_BOOKING_DATE_MISSING`.
- Salden: „Saldoübertrag Vormonat“ (nur bei Guthaben gedruckt) als Anfangssaldo mit Datum, „Saldo“ als Endsaldo zum
  Abrechnungsdatum. Prüfung Übertrag (sonst 0) + Umsätze = Saldo (`BALANCE_MISMATCH`). Ein Belastungssaldo wird zum
  vereinbarten Zahlungstermin vom Referenzkonto eingezogen und erscheint auf der Folgeabrechnung nicht: Attribute
  `settlement_amount` (Abrechnungsbetrag) und `settlement_kind` (`REFERENCE_ACCOUNT_DEBIT` bzw. `CARRIED_FORWARD`).
  Der Einzug selbst ist nicht datiert und kein Vorgang dieses Belegs.
- Prüfung: 8 synthetische Tests (`tests/unit/test_miles_and_more.py`, Mastercard-Testnummer, erfundene Daten); Steuerart großgeschrieben wie bei allen Banken; Suite
  840 bestanden (ein Fehlschlag nur wegen der Versionsangabe des installierten Pakets), Ruff F sauber. Echte Belege
  lesend: 11 Umsatzabrechnungen Februar–Dezember 2026, alle erkannt, ohne Befund, Saldo jeweils stimmig, keine volle
  Kartennummer im Ergebnis.

## 0.67.0 (14. Dezember 2026) – Bank of Scotland und pbb direkt für V10

- **Bank of Scotland (Plugin 1.3):** `detect` prüft den Kontoauszug (Bankname, Buchungstabelle, „RECHNUNGSABSCHLUSS“) vor den Informationsbelegen. Der Fußtext „Weitere Informationen zur Einlagensicherung …“ traf sonst das Muster der Einlagensicherungsinformation; 8 echte Auszüge (Tagesgeld 2022, Festgeld 2024–2026) wurden so ohne Buchungen als Information erkannt.
- **pbb direkt (Plugin 1.3):** Die Steuerbescheinigung liefert zusätzlich `annual_tax_statements` (Jahressummen laut Bank) mit Kundennummer („Kunde: n“, auf allen Seiten gleich). Gelesen wird nur die Lage „<Bezeichnung> <Betrag> EUR“, höchstens zwei Erläuterungszeilen ohne Betrag, dann „-Zeile n Anlage KAP-“ (`tax_certificate_lines.inline_rows`); jede Bezeichnung genau einmal über alle Seiten, sonst unbekannt. Das bisherige Ereignis `TAX_INFORMATION` bleibt unverändert.
- Festgeldanlage/-schließung (BoS) und Festgeldbestätigung (pbb) bleiben Mitteilungen (`PARTIAL`): gebucht wird die Umbuchung über die Kontoauszüge beider Konten.
- Korpusvergleich 0.66.0 → 0.67.0 über den ganzen Ordner „Bankdokumente“ (3.375 PDFs): geändert nur die 8 BoS-Auszüge (jetzt `kontoauszug` mit Buchungen) und die 2 pbb-Steuerbescheinigungen (Jahressummen); alle übrigen unverändert. Parser-Suite: 841 bestanden (ein Fehlschlag nur wegen der Versionsangabe des installierten Pakets).

## 0.66.0 (14. Dezember 2026) – comdirect-Steuerbescheinigung, Fusionsspitze, Deka-Sparplan

- **P6 comdirect-Steuerbescheinigung (Plugin 2.4, Handler jetzt `IMPLEMENTED`):** `extraction/pdf.py` baut die Bescheinigungsseite über die Textpositionen aus pypdf (`visitor_text`, keine neue Abhängigkeit) zeilenweise neu auf und hängt einen alleinstehenden Betrag an die geometrisch nächste Zeile „Zeile n Anlage KAP“ ohne eigenen Betrag (≤ 10 pt, zweitnächste ≥ 6 pt weiter, kein zweiter Betrag für dieselbe Zeile; sonst keine Zuordnung). `comdirect_documents.annual_tax_certificate` liest je Bezeichnung (Formularzeilen wechseln je Jahr) Kapitalerträge, Aktiengewinne, Sparer-Pauschbetrag, KapESt, Soli, KiSt (mehrere Felder nur, wenn alle 0; nie summiert) und angerechnete ausländische Steuer, dazu die Kundennummer. Nicht lesbar → `COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED`, Wert unbekannt.
- **P7 comdirect „Verkauf der Spitze resultierend aus FUSION“:** als `wertpapierverkauf` des alten Fonds (Name, WKN, Stück aus „unter Ausbuchung von:“, Kurs, Gutschrift vor Steuern, Geschäftstag, Valuta); keine Steuer (separate Steuermitteilung).
- **D6 Deka-Sparplan (Plugin 1.7):** „Kauf“/„Lastschrifteinzug“ im Jahresbericht als `BUY` mit Stückzugang und erwarteter Belastung, nur wenn Anteile × Preis den Betrag bis auf die Rundung der Anteile treffen.
- Korpusvergleich 0.65.1 → 0.66.0 über den ganzen Ordner „Bankdokumente“ (3.375 PDFs; 21 mit Seiten ohne Text gesondert voll geparst): geändert nur die 12 comdirect-Bescheinigungen (Jahressummen, Warnung entfällt), die Fusionsspitze und die Deka-Berichte 2013/2014 (je 24 Käufe, Umsatzwarnungen entfallen). Parser-Suite: 838 bestanden (ein Fehlschlag nur wegen der Versionsangabe des installierten Pakets).

## 0.65.1 (14. Dezember 2026) – Prüfbefund M4: gestapelte Beträge

`tax_certificate_lines`: Steht ein Betrag allein auf seiner Zeile vor der Bezeichnung, darf die Zeile davor kein alleinstehender Betrag sein; gestapelte Beträge gelten als Spaltenlage und liefern keinen Wert (bisher wurde der letzte Betrag der ersten Bezeichnung zugeordnet). Renault 2.5, Bank of Scotland 1.2. Synthetischer Negativtest; ein aus einem echten Beleg stammender Testwert im Spaltentest durch einen synthetischen ersetzt. Korpusvergleich Renault (186) und Bank of Scotland (67) gegen 0.65.0/0.64.0: unverändert, weiter 8 bzw. 5 Bescheinigungen mit Jahressummen. Parser-Suite: 832 bestanden (ein Fehlschlag nur wegen der Versionsangabe des installierten Pakets).

## 0.65.0 (14. Dezember 2026) – Renault-Steuerart in Großschreibung

`renault.kontoauszug` (Plugin 2.4) liefert die Steuerart der Steuerzeilen im Rechnungsabschluss als `CAPITAL_GAINS_TAX`, `SOLIDARITY_SURCHARGE` und `CHURCH_TAX` wie alle übrigen Banken (bisher kleingeschrieben; V10 erkannte die Steuern nicht). Korpusvergleich Renault 0.64.0 → 0.65.0: 69 von 186 Belegen geändert, ausschließlich in der Schreibweise der Steuerart. Parser-Suite: 831 bestanden (ein Fehlschlag nur wegen der Versionsangabe des installierten Pakets).

## Bankdokumente-Ordnerprüfung: Steuerbescheinigungen Renault/Bank of Scotland, zwei Titelvarianten (14.12.2026)

- Anlass: lesende Prüfung des Nutzerordners „Bankdokumente“ (3.375 PDFs, alle Inhalte verschieden, neun Banken) mit
  0.63.0. Befund: 3.351 erkannt, 3 ohne Erkennung, 21 mit mindestens einer Seite ohne Textebene (davon nur 10 ganz ohne
  Text: Baader-Kryptoabrechnungen 2025 → OCR, nicht Parserumfang), 0 Parse-Fehler. Lücken und Priorität in V10
  `docs/TASKS.md` („Bankdokumente-Ordnerprüfung“, P1–P9).
- **Paket 0.64.0** (API/Schema unverändert, `AnnualTaxStatement` wie D1/F3):
  - Renault-Jahressteuerbescheinigung ab Kalenderjahr 2020 und Bank-of-Scotland-Steuerbescheinigung liefern
    `annual_tax_statements` (Kapitalerträge Zeile 7, Sparer-Pauschbetrag, KapESt, Soli, KiSt – nur gedruckte Zeilen).
    Gelesen werden nur zwei strenge Zeilenlagen (`plugins/tax_certificate_lines.py`): „Betrag Bezeichnung … Zeile n
    Anlage KAP“ (Renault) und „Bezeichnung / Zeile n Anlage KAP / Betrag Euro“ (Bank of Scotland); jede Bezeichnung genau
    einmal, höchstens zwei Erläuterungszeilen ohne Betrag dazwischen, sonst unbekannt. Kundennummer als
    `customer_number`, keine Konto-/Depotnummer (Bescheinigung gilt für alle Konten des Kunden). Kennung aus Bank,
    Kundennummer und Jahr: eine Neuausstellung ersetzt die frühere. Spaltenlage (Renault bis 2019) → keine Werte, Hinweis
    `TAX_CERTIFICATE_LAYOUT_UNSUPPORTED`. Beide Handler jetzt IMPLEMENTED (94 IMPLEMENTED, 18 PARTIAL).
  - ING „Verlustverrechnung / Steuerverprobung – Zusatzbeleg“ (ältere Titelvariante) → `verlustverrechnung_zusatzbeleg`
    (Information, Datum „Verlustverrechnung vom“).
  - Baader „Verlängerung der Angebotsfrist zum Übernahmeangebot“ → `wertpapier_avis` (Information).
  - Pluginversionen: Baader 2.6, ING 2.4, Renault 2.3, Bank of Scotland 1.1.
- Prüfung: synthetische Tests in `tests/unit/test_document_information.py` (beide Zeilenlagen, Neuausstellung,
  doppelte Bezeichnung, durch fremden Betrag getrennte Zeile, Spaltenlage, mehrdeutiges Steuerjahr, zwei Titelvarianten);
  Suite 827 bestanden (ein Fehlschlag nur wegen der 0.63.0-Metadaten der editierbaren Installation im Haupt-Checkout),
  Ruff F sauber. Korpusvergleich 0.63.0 gegen 0.64.0 über alle 3.375 PDFs: genau 21 Belege geändert (13 Bescheinigungen mit
  Jahressummen, 5 Spaltenlage mit neuem Hinweis, 3 neu erkannt), alle übrigen unverändert.

## Deka D7: Kirchensteuer der Steuerbescheinigung (13.12.2026)

- Deka-Plugin 1.6: `church_tax` („Kirchensteuer zur Kapitalertragsteuer“, KAP Zeile 39) wird gelesen, wenn Bezeichnung,
  Betrag und „KAP: Zeile n“ in einer Zeile oder unmittelbar untereinander stehen (Lage aller Bescheinigungen ab 2016).
  Leerzeile oder fremder Text dazwischen → unbekannt. Andere Bezeichnungen bleiben einzeilig. Spaltenlage 2013/14
  unverändert ohne Werte.
- Prüfung: Suite 820 bestanden (neuer Test zur Dreizeilenlage). Echte Belege lesend: 9 Bescheinigungen/Jahresberichte,
  14 Jahressummen 2016–2025 mit Kirchensteuer.

## Deka D5: Ertragsabrechnung im Depot-Tagesauszug (13.12.2026)

- Neuer Handler `ertragsabrechnung` (Deka-Plugin 1.5, 115 Handler, API/Schema unverändert). Erkennung: Deka,
  „Depot-Tagesauszug“ und Blocktitel „ERTRAGSAUSSCHÜTTUNG“ (bis 2015 ohne, ab 2016 mit „/ KAUF AUS ERTRAG“); vor den
  Informationshandlern. Je Block: `DIVIDEND` mit Bruttoausschüttung (EXPECTED) und Steuerereignis (`gross_income`,
  `actually_withheld_tax`; bei gedruckter Zeile „- Verrechnete Steuern“ zusätzlich `TOTAL_WITHHOLDING`, Aufteilung
  KapESt/Soli/KiSt nicht gedruckt) und `REINVESTMENT` mit Wiederanlagebetrag, Stückzugang und Handel (Kurs,
  Auftragsnummer). Vorgangskennung wie im Quartalsbericht (Depot, Unterdepot, Fonds, Abrechnungstag,
  Wiederanlagebetrag, Stück). Prüfungen: Ausschüttung − Steuern = Wiederanlage, Bestand alt + Umsatz = Bestand neu,
  sonst Abbruch. Kein Steuerjahr am Steuerereignis (je Unterdepot ein Ereignis desselben Fonds; das Jahr folgt dem
  Abrechnungstag), sonst `DUPLICATE_TAX_EVENT`.
- Grenze: Zwei Unterdepots mit gleichem Bruttobetrag am selben Tag meldet die allgemeine Validierung als mögliche
  Dublette (kein unterscheidender Text); in den echten Belegen nicht aufgetreten.
- Prüfung: vier synthetische Tests (beide Textlagen, Steuer, Summenprüfung, gleiche Kennung wie Bericht); Suite 819
  bestanden, Ruff F sauber. Echte Belege lesend: 14 Tagesauszüge 2014–2026, alle erkannt und ohne Validierungsbefund;
  9 Blöcke mit verrechneten Steuern; alle Vorgänge außer Februar 2015 haben dieselbe Kennung wie im Jahresbericht.

## Deka D4: Steuerbescheinigung im Jahresdepotauszug-Anschreiben (13.12.2026)

- Seit dem Jahresdepotauszug 2025 liegt die Deka-Jahressteuerbescheinigung im Anschreiben „Jahresdepotauszug
  <Jahr> und Allgemeine Geschäftsbedingungen“ (Bescheinigung, Hinweise, AGB in einer PDF). Die Depotnummer steht
  dort nur im Betreff „Mitteilung zu Ihrem DekaBank Depot“; bisher wurde der Beleg deshalb nur als Kundeninformation
  erkannt. `CERTIFICATE_DEPOT` akzeptiert jetzt beide Formen; Auswertung unverändert wie D1/D2 (nur Zeilen
  „Bezeichnung Betrag KAP: Zeile n“, Steuerjahr aus der Bescheinigung). Deka-Plugin 1.4, Paket weiterhin 0.63.0,
  API/Schema unverändert.
- Prüfung: `test_certificate_in_annual_statement_letter_with_terms_deka_d4` (synthetisch, ohne Korrektur rot);
  Parsersuite 815 bestanden, Ruff F sauber. Echte Deka-Belege lesend: 61 PDFs, nur das Anschreiben 2025 wechselt
  von `kundeninformation` zu `steuerbescheinigung` (Steuerjahr 2025, fünf Werte, keine Hinweise); alle übrigen
  unverändert.

## Offene Dokumentklassen und comdirect-Ausführungsbestätigung (13.12.2026)

- Implementiert: 25 neue Informationshandler, Renault-Umsatzübersicht aktiviert;
  114 Handler insgesamt (91 IMPLEMENTED, 20 PARTIAL, drei METADATA_ONLY).
  comdirect-Ausführungsbestätigung und Fondsfusion sind PARTIAL ohne Geld- oder
  Stückbewegungen. Gedrucktes Briefjahr und deutsche Langdaten behalten ihre
  Fundstellen; fehlende Tage werden nicht erfunden.
- Automatisch geprüft: 813 Parser-Tests, Ruff F bestanden. Im V10-Sortierer
  23 Tests bestanden, ein Windows-Symlinktest mangels Berechtigung übersprungen.
  Die drei ausdrücklich benannten comdirect-Originale nur gelesen: Fondsfusion
  zweimal 2020, Ausführungsbestätigung 2017.
- Lesende Korpussichtung: Ausgangslauf 1.805 PDFs, davon 1.610 vollständig,
  159 ohne Typ, sechs ohne Jahr und 30 Lesefehler. Die schnelle separate
  PDFium-Sichtung fand 189 ohne Typ, darunter zwölf ohne Textebene. Diese beiden
  Verfahren sind nicht dieselbe Qualitätsprüfung. Nachprüfung dieser 189:
  100 vollständig, 17 Typ erkannt mit unvollständiger Zuordnung, 15 ohne Typ;
  57 Quellpfade waren inzwischen nicht mehr vorhanden. Keine globale
  Verbesserungsquote aus diesem veränderten Dateibestand ableiten.
- Nutzerprüfung offen: Sortierer neu starten, Vorschau erstellen, die neuen
  Typen und Zieljahre prüfen. Unveröffentlichter lokaler Arbeitsstand 0.63.0;
  kein neuer Release oder Commit. Keine Originaldateien durch diese Prüfung
  verändert, verschoben oder gelöscht.

## Vier weitere erkannte Belege mit fehlendem Jahr (13.12.2026)

Baader-Kapitalmaßnahmenhinweis erhält Datumsreferenz zum bestehenden Ereignistag. Bei jahresübergreifenden Informationsberichten bleiben Zeitraum und einzelner Endstichtag getrennt; dadurch kein falscher Dokumentjahreskonflikt. comdirect-Handelsbelege einschließlich PP-Variante erhalten eine eindeutige explizite Datum-Fundstelle; Handelstag und Valuta bleiben unverändert. Einfaches älteres Kosten-Kopfdatum ohne Uhrzeit wird nur mit übereinstimmendem datierten Seitenfuß akzeptiert. Vier benannte Originale ausschließlich lesend geprüft: Kapitalmaßnahme 2025, Zinsabschluss 2026, Buchungsanzeige 2020, Kosteninformation 2018. Gesamte Suite 749 Tests und Ruff F bestanden. Pluginversionen Baader 2.5, comdirect 2.3, PP pp-c08d5053.1; Paket weiterhin lokaler unveröffentlichter 0.63.0-Arbeitsstand.

## Folgeprüfung ING und FNZ-Depotbestand (13.12.2026)

FNZ-Plugin 2.8 erkennt gedruckte Depotbestandsübersichten mit ausdrücklichem Datum/Uhrzeitkopf. Typ und Berichtsdatum mit Originalfundstelle, PARTIAL ohne Bestandswerte oder Snapshot. Kursdatum einzelner Positionen ist kein Ersatz. Erneut benannte ING-Orderlöschung in frischem V10-Prozess bereits korrekt mit Jahr 2025 erkannt; keine neue ING-Codeänderung erforderlich. Beide Originale nur gelesen und nachgeprüft, FNZ jetzt mit Jahr 2026. Registry 89 Handler: 75 IMPLEMENTED, zehn PARTIAL, vier METADATA_ONLY. Synthetische Fälle für Kopfdatum neben abweichendem Kursdatum, falsche Bank, fehlenden Zeitstempel und ungültige Uhrzeit. Details/Prüfzahlen in V10 TASKS.

## Dokument-Sortierer: Parser-Erweiterung 0.63.0 (12.12.2026)

Aktuellster Folgeauftrag: Renault-Steuerbescheinigung, ING-Bargeld-Aktivierung, ING-Entgeltaufstellung, ING-Orderlöschung, Deka-Vertragsbedingungen und pbb-Dokumentdatum ergänzt. Renault-/ING-Entgeltbeträge bleiben ausdrücklich nicht ausgewertet. Textvorbereitung 7.3.4 korrigiert die pauschale Vererbung jeder Seitendiagnose auf jede Textzeile; lokale Beschädigungen und betroffene Glyphen bleiben markiert, die Seitenwarnung bleibt erhalten. Damit sind die benannten Renault-Auszüge mit sauberer Datumszeile jetzt automatisch zugeordnet. 88 Handler, gesamte Suite 738 Tests bestanden, Ruff F bestanden. Deka-Deckblätter ohne Datum liefern keinen erfundenen Jahreswert. Pluginversionen ING 2.3, Deka 1.3, Renault 2.2, pbb 1.2. Zusätzliche PDF-Leerzeichen im pbb-Kopfdatum werden mit unveränderter Kalenderprüfung gelesen; unsichere Anhänge verhindern keinen sauberen Datumsnachweis auf der ersten Seite.

Weiterer Folgeauftrag: Wertpapier-Avise als Baader-Übernahme-/Abfindungsangebote, comdirect-Verwahrentgelt Xetra Gold und Deka-AGB-/Preisinformationen zuordnen. Belegte Kopf-/Wirksamkeitsdaten, keine aus Fristen oder Dateinamen erfundenen Dokumentdaten. comdirect-Titelvariante „Ordentliche Hauptversammlung“ und Verknüpfung des Thesaurierungs-Vorgangstags mit Zuflussbeleg ergänzt. Pluginversionen comdirect 2.2, Baader 2.4, Deka 1.2. 84 Handler, gesamte Suite 721 Tests bestanden, Ruff F bestanden. Drei benannte Krypto-PDFs unabhängig mit pypdf/PDFium ohne Textbefund: aktuell manuelle Zuordnung beziehungsweise spätere OCR nötig; keine Erkennung aus dem Namen behauptet.

Letzter Folgeauftrag: fünf zusätzliche Titelvarianten für FNZ/ING/Baader, Zuordnung und benanntes Datum/Zeitraum; vier davon PARTIAL mit explizitem Hinweis auf fehlende Betrags-/Buchungsauswertung. ING-Hauptversammlungsmitteilung als reine Information. Pluginversionen: FNZ 2.7, ING 2.2, Baader 2.3. 81 Handler; Gesamtsuite 714 Tests bestanden, Ruff F bestanden. Neun weitere Originale ausschließlich lesend geprüft: acht vollständig zugeordnet, Renault weiterhin mit unsicherer Datumsfundstelle manuell zu prüfen. Der Sortierer kann zusätzlich den explizit verknüpften Jahresstand eines TaxEvent als Jahresnachweis verwenden, sofern Steuerjahr und zuverlässiger Beleg übereinstimmen. Keine Änderung von Finanzbeträgen oder Stornowirkung.

Ergänzung nach weiteren Nutzerbelegen: comdirect-Kosteninformationen erhalten das belegte Ausstellungsdatum aus dem Datum-/Uhrzeitkopf mit Kontrolle vorhandener Seitenfußdaten. Finanzreport-Plugin 3.2 liefert die fehlende report_date-Evidence auch ohne Depot-Snapshot; die bestehende Auswahl des Berichtsstichtags bleibt erhalten. Acht weitere Originalbelege nur gelesen, alle vollständig zugeordnet. Abschließende Parser-Gesamtsuite: 698 Tests bestanden; Ruff F bestanden. Tests prüfen unter anderem ungültige Datums-/Uhrzeitangaben, widersprüchliche Seitenfußdaten, beliebige fachfremde Datumszeilen und Reportdatum ohne Depot-Snapshot. Nutzerprüfung weiterhin offen.

- Umgesetzt: comdirect-Hauptversammlungseinladung als Information mit Veranstaltungstermin, comdirect-Jahressteuerbescheinigung mit separatem Dokumentdatum/Steuerjahr, FNZ-Konto-flex mit zeilenweise getrennten IBAN-/Saldoangaben sowie semantischer Buchungsdatumsbeleg der FNZ-Umsatzabrechnung. Schema bleibt 1.29.0, Pluginversionen comdirect 2.1 und FNZ 2.6. Steuerbescheinigung ist PARTIAL: keine Jahressummen und Steuerbeträge; entsprechender Hinweis wird geliefert. Keine erfundenen Geld-/Stückbewegungen.
- Automatisch geprüft: gesamte Paket-Suite 691 Tests bestanden, Ruff F über die betroffenen Python-Dateien bestanden. Synthetische Tests prüfen Dokumenttypen, Kalender-/Dokumentdatum, abweichende Jahre, widersprüchliche Angaben, falsche Bank/irrelevante Titelwörter, ungültige Daten, mehrzeilige IBAN/Salden und verkürzte/überlange IBAN. Lokale veraltete Egg-Metadaten vor der erfolgreichen Gesamtsuite neu erzeugt; erste Installationsprobe am gesperrten Temp-Pfad anschließend mit einem Arbeitsverzeichnis als Temp korrigiert.
- Originalprüfung: sechs ausdrücklich benannte Dokumente nur gelesen; Zuordnungen in V10 TASKS dokumentiert. Keine Kontodaten, Belegtexte oder echten Dateinamen in Tests/Berichte übernommen. Keine Originale kopiert, verschoben oder gelöscht.
- Nutzung: Paket lokal editable in der V10-Umgebung installiert. V10-Git-Release-Pin unverändert, da dieser Arbeitsstand noch nicht veröffentlicht ist. Nutzerprüfung offen: Sortierer neu starten, Vorschau erstellen und Zuordnung kontrollieren. Für die Steuerbescheinigung bleibt eine Erweiterung um Jahressummen ein eigener fachlicher Schritt.

Abgleich mit `PortmanV10/portman-v10/docs/Parserauftrag.md` vom 9. November 2026.
Die Parserimplementierung liegt in `PortmanParserLab`; V10-Pin, Allowlist,
Importregeln und Weboberfläche sind nicht geändert.

## Abhakliste

- [x] **Arbeitsphase A – Bestandsmatrix:** 42 Registry-Handler mit Status,
  synthetisch belegten Varianten, DTO-/Feldbefund, Evidenz, Testabdeckung,
  Lücken und Confidence-Grenzen. Ausführbarkeit wird nicht als Formatfreigabe
  behandelt.
- [x] **V10-31-Auswahl:** Baader `wertpapierabrechnung` bleibt die ausgewählte
  Variante als Zweitbeleg zu einem existierenden Kauf/Verkauf. Parserhandler und
  synthetische Kauf-/Verkaufsfälle sind vorhanden. Das erweitert weder V10s
  Allowlist noch die Buchungswirkung.
- [x] **V10-40-Vertrag:** Gerichteter `ExchangeRate`-Wert mit exakter Decimal-
  Präzision, getrennten Währungen, fester Richtung und Evidence. Bank of
  Scotland liest ausdrücklich gelabelte Zeilen; der comdirect-Wertpapierhandler
  liefert zusätzlich genau einen klar gerichteten `1 Währung = Kurs Währung`
  Wert. Der bisherige ungerichtete Trade-Kurs bleibt davon getrennt.
- [x] **V10-52-Vertrag:** Gegenpartei und Zweck sind getrennte Rohtextfelder mit
  eigenen Evidence-IDs. Die bestehende Extraktion bleibt auf explizite Labels in
  derselben Bank-of-Scotland-Buchungszeile beschränkt.
- [x] **V10-24 / Abschnitt 4.4:** `TaxEvent` führt getrennte Evidence-IDs für
  Steuerjahr, steuerliches Zuflussdatum und ausdrücklich verbrauchten
  Freistellungsauftrag. Das Jahr stammt nur aus einem expliziten Steuerjahr oder
  dem belegten Zuflussdatum. Ein generischer Freistellungsauftragbetrag wird
  nicht als Verbrauch ausgegeben. Schema `1.7.0` wird mit leeren Zusatzfeldern
  auf `1.8.0` normalisiert.
- [x] **V10-74 / Abschnitt 4.5:** Ein ausdrücklich betiteltes
  Dividenden-/Ertragsstorno wird als `REVERSAL` ausgegeben. `ReversalDetails`
  trennt Originalreferenz, Ex-Tag, Zahltag, Geschäftstag, Valuta, Buchungstag
  und Stückzahl mit eigener Evidence vom Stornobeleg und dessen Referenz.
  Stornobetrag und Steuerkorrekturen bleiben getrennt; fehlende Originalangaben
  bleiben unbekannt. Normale Dividendengutschriften bleiben unverändert.
- [x] **V10-76 / Abschnitt 4.6:** Ein Datum in der comdirect-Verrechnungszeile
  wird nur bei eindeutiger Spaltenüberschrift `Valuta` oder `Buchungstag`
  übernommen. `FinancialEvent` behält Datumsart und Evidence; bei Wertpapier-
  geschäften wird ein Buchungstag separat vom Valutadatum ausgegeben. Unbeschriftete
  Datumswerte bleiben unbekannt. Synthetische Regressionen decken Einlösung,
  Kauf, Verkauf, Dividende und fehlende Datumsbedeutung ab.
- [x] **§5.1-Variantenbefund:** ING, Baader, Deka und FNZ sind anhand der
  vorhandenen positiven synthetischen Fälle sowie fachlichen Negativ-/Unbekannt-
  fällen einzeln dokumentiert. Zusätzliche Layouts bleiben ohne konkrete
  Einzelauswahl offen; fehlende negative Layout-Erkennung ist ausdrücklich
  benannt.
- [x] **V10-81 Finanzreport:** Betrag am Ende einer Zweckzeile schließt die
  richtige Buchung; ein neues Datumspaar trennt einen unvollständigen Block mit
  `INCOMPLETE_BOOKING` und eigener Fundstelle. Historische Parserpfade trennen
  ebenfalls; `BALANCE_MISMATCH` wird nicht korrigiert.
- [x] **V10-83 Finanzreport:** Name/WKN/gültige ISIN und eng formatierte
  Buchungsreferenzen werden mit Feldfundstellen ausgegeben. Fehlende/ungültige
  ISIN, ungültige/mehrdeutige Referenzen, Gehaltszeilen und JSON-Roundtrip sind
  synthetisch geprüft. Die Zeile bleibt eine Geldbuchung ohne Stückbewegung.
- [x] **V10-82 Parseranteil:** Unvollständige Buchungs- und Saldenmeldungen
  behalten eine Quellfundstelle; Buchungswarnungen bleiben ereignisbezogen,
  Kontosaldenmeldungen außerhalb einzelner Events. `Issue` hat kein eigenes
  `account_id`; eine solche Zuordnung wird nicht erfunden.
- [x] **V10-85 Parseranteil:** Depot-Snapshots liefern feldbezogene Fundstellen
  für Wertpapierkennung, Name, Stückzahl, Kurswert, Währung und erkannte
  Verwahrart. Ein USD-Stückkurs macht den Kurs UNKNOWN, verhindert aber nicht
  den belegten Bestand. Verwahrart ist ein neues optionales DTO-Feld.
- [x] **V10-86 / Abschnitt 4.10:** Depotpositionen enthalten Kaufwert und
  Gewinn/Verlust als exakte Dezimalwerte mit je eigener Fundstelle; Kaufwert-
  Währung folgt der EUR-Spalte. Stückzinsen werden nur bei expliziter Zeile
  ausgegeben. Fehlende Einzelwerte bleiben unbekannt; die bestehende
  Abstimmungsmeldung bleibt erhalten.
- [x] **V10-94 / Abschnitt 4.11:** Das 2017er Layout erkennt eine alleinstehende
  WKN mit anschließendem Namen und Wertezeile; Verwahrart bleibt unbekannt.
  `Depot +Betrag` wird als Übersichtswert geprüft. Ein Depotabschnitt ohne
  erkannte Position erzeugt `DEPOT_POSITIONS_UNRECOGNIZED` mit Fundstelle.
  Bestehende Layouts bleiben regressionsgeprüft.
- [x] **API-/Schema-Versionierung:** Paket/API `0.8.8` / `0.10`, Ergebnis-
  schema `1.10.0`; ältere Ergebnis-Schemata `1.5.0` bis `1.9.0` werden
  rückwärts normalisiert.
- [x] **V10-87 Vertragsnachbesserung:** `DepotPosition` hat explizite
  Währungsfelder für Kurswert, Kaufwert, Gewinn/Verlust und Stückzinsen.
  Feldzugeordnete Fundstellen mit Seite, Auszug und Quelle bleiben je Bankwert
  im JSON erhalten. Alte Schema-1.10-Ergebnisse übernehmen die frühere
  `currency` als `market_value_currency`; übrige neue Angaben bleiben ohne
  Beleg unbekannt. Schema 1.11.0 ist abwärtslesend normalisiert.
- [x] **V10-Integration der Reportwerte:** Lokaler V10-Parserpin 0.35.3; Einstandskurs,
  Kurswährung, WKN und Quellenfundstellen laufen durch Vorschau, JSON, SQLite und Bestandsansicht
  (V10-224 bis V10-228). Portable Veröffentlichung bleibt eine getrennte V10-Aufgabe.

## Nachträge zu Parserauftrag 4.12 und 4.13 (10. November 2026)

- [x] **V10-74 / Abschnitt 4.12:** Ein ausdrücklich belegter Dividendenstorno
  wird als `ACTUAL` ausgegeben, wenn Belastungsbetrag/-richtung, Währung,
  Kontokennung und Valuta oder Buchungstag erkennbar sind. Fehlt etwas, bleibt
  der Cashstatus `EXPECTED` und `COMDIRECT_REVERSAL_CASH_UNCONFIRMED` benennt
  die fehlende Information mit Fundstelle. Meldung zur offenen
  Ursprungsverknüpfung und das `REVERSAL`-Ereignis bleiben bestehen.
- [x] **V10-97 / Abschnitt 4.13:** Gleich-signierte Ereignisse werden bei
  beidseitig belegten, unterschiedlichen sicheren Referenzen oder bei
  unterschiedlich belegtem Zweck-/Gegenpartei-Text nicht als Dublette gewarnt.
  Textvergleich nutzt NFKC, zusammengefasste Leerzeichen und `casefold`;
  fehlende Angaben bleiben unbekannt. Warnungen benennen den erkannten Grund.
- Paketversion: `0.8.10`; API `0.10` und Ergebnisschema `1.11.0` bleiben
  unverändert, da keine DTO-Felder hinzugekommen sind.

## Prüfung und Wheel

Prüfstand am 10. November 2026:

- Parsersuite: `341 passed`.
- Ruff: `python -m ruff check src tests` – sauber.
- `git diff --check` – sauber.
- Wheel gebaut: `portman_parsers-0.8.9-py3-none-any.whl`.
- Wheel in getrenntes Zielverzeichnis installiert; Import dort bestätigt
  Paket `0.8.9`, API `0.10`, Schema `1.11.0` sowie explizite Währungen und
  feldzugeordnete Fundstellen für die Finanzwerte.
- SHA-256: `ad35f51576064034f926c2607ac9c5901d951be470af097771e2f84ab9f7e6f9`.

## Übergabegrenze

Keine echten Belege wurden hinzugefügt. Die synthetischen Ergebnisse belegen nur
die ausdrücklich genannten Textmuster, nicht alle comdirect-Layoutvarianten.
Der portable Parserpin `0.7.0` / API `0.6` / Schema `1.6.0` bleibt unverändert;
die neue Version ist nur als lokales V10-Wheel installiert. Die Testbelege sind
synthetisch und ersetzen keine Prüfung eines bereinigten Originalreports.

## Abschluss der neuen Parseraufträge – 10. November 2026

Parser 0.8.10 wurde als Wheel gebaut und lokal für V10 installiert. `API_VERSION` 0.10 und Schema 1.11.0 bleiben unverändert. ParserSuite mit installiertem Wheel: 352 Tests bestanden; `python -m ruff check src tests`: sauber. Wheel-SHA-256: `00ed879042e190df0d05edb4aa10687cb424200d95e7297d5d26e8d0908fefac`.

Abschnitt 4.12 gibt belegte Storno-Geldbewegungen nur bei erkennbarem Betrag/Richtung, Währung, Konto und Valuta/Buchungstag als `ACTUAL` aus; andernfalls bleibt `EXPECTED` samt konkretem Hinweis. Abschnitt 4.13 unterdrückt `POSSIBLE_DUPLICATE` nur bei beidseitig belegten, abweichenden Referenzen oder Buchungstexten; unbekannte Angaben bleiben ungeklärt.

Die V10-Kernarbeit zu V10-97 ist separat in `docs/Parserpruefung.md` dokumentiert. Der portable Pin bleibt bis zu einer gesonderten Veröffentlichung auf 0.7.0.

## Abschnitt 4.14 – Finanzreport-Dublettenabgleich

Umgesetzt am 10. November 2026: Die Signatur vergleicht je Geldbewegung
`account_id` (ersatzweise `account_ref`), Betrag, Währung und Buchungsart sowie
die belegte Datumsart. Im Comdirect-Finanzreport werden Referenzzeilen der
Vorgänge „Übertrag / Überweisung“ und „Entgelte“ strukturiert ausgegeben;
Verwendungszweck und ausdrücklich beschrifteter Überweisungsempfänger erhalten
eigene Fundstellen. Die Referenz wird nur bei genau einem isolierten
alphanumerischen Token im passenden Vorgangsblock übernommen. Entgelte werden
als `FEE_DEBIT`, Überweisungen als `TRANSFER` typisiert. Synthetische Tests
prüfen verschiedene Konten, Buchungsarten und Datumsarten sowie gleiche und
abweichende Referenzen/Texte. Parsersuite: 357 bestanden; Ruff und
`git diff --check` sauber. Keine Originalbelege geprüft.

Wheel `portman_parsers-0.8.11-py3-none-any.whl` wurde in der lokalen V10-`.venv`
installiert und durch `direct_url.json` bestätigt. SHA-256:
`0bd51bda9b6b23783ed56bc3cd7294396232328cf15da4eb33df1edd9f21940b`.
API `0.10` und Ergebnisschema `1.11.0` bleiben unverändert.

## Abschnitt 4.15 – Finanzreport 2016–2022

Parser 0.9.0 / API 0.11 / Schema 1.12.0 ergänzt den Kreditkartenkontotyp und
die belegten Originalbetragsfelder an Geldbewegungen. Ein- und zweizeilige
Vorgangsreferenzen werden in den Finanzreportzeilen erkannt; die Teile einer
zweizeiligen Referenz werden mit Leerzeichen verbunden und beim Wertpapier
nicht als Name ausgegeben. Visa-Kartenabschnitte werden im historischen und
IBAN-basierten Finanzreportpfad als eigenes Konto geparst, mit Buchungs- und
Valutadatum, Salden und Kartenbewegungen. Fremdwährungsbetrag und Währung
bleiben getrennt vom EUR-Buchungsbetrag. Ein Wechselkurs wird nur bei
explizitem Währungspaar und expliziter Richtung ausgegeben; ein bloßer Kurswert
erzeugt einen konkreten Hinweis statt einer geratenen Richtung. Unbekannte
Kreditkartenabschnitte erzeugen `ACCOUNT_SECTION_UNRECOGNIZED`.

Synthetische Prüfungen: Layoutmuster 2016/2019/2022, Visa-Karte historisch und
im Kernlayout, ungerichteter Kurs, Kontosalden, zweizeilige Referenz, Name/WKN/
ISIN, JSON-Roundtrip und Regressionen. Wheel
`portman_parsers-0.9.0-py3-none-any.whl`, SHA-256
`686ba50f8b4f57644fb59222ce63d58053fab5cdf932b3553816acd88b3c36ee`.
Isolierte Installation und vollständige Parsersuite: 365 Tests bestanden;
Ruff und `git diff --check` sauber. Das Wheel wurde am 10. November 2026 in
die V10-`.venv` installiert; der Import bestätigt Paket 0.9.0, API 0.11 und
Schema 1.12.0. Die erforderliche V10-Integration für API 0.11 / Schema 1.12.0
und die Prüfung mit Originalbelegen bleiben offen.

## Abschnitt 4.15 Ergänzung und 4.16 – historische Reports

Parser 0.9.1 ergänzt den Umgang mit Finanzreports ohne Depot- oder
Kundennummer: Die belegte Stammnummer aus „Ihre Kontonummer“ wird als
Depotnummer verwendet. Fehlt auch diese, bleibt die Depotnummer unbekannt und
`DEPOT_NUMBER_MISSING` mit Fundstelle wird ausgegeben; die Kontobuchungen
bleiben erhalten. Fremdwährungsbeträge hinter „Betrag:“ werden auch dann als
Originalbetrag erkannt, wenn Währung und Kurs in der Folgezeile stehen; der
EUR-Buchungsbetrag wird weiter ausschließlich aus der abschließenden
EUR-Betragszeile übernommen. Visa-Kontoname und -nummer enthalten weder Limit
noch Saldo; eine Kartenkennung wird nur aus dem belegten Headerwert übernommen.

Synthetische Regressionen: 2013er Depotübersicht mit/ohne Stammnummer,
Kontobuchungen trotz fehlender Depotnummer, Visa-Kopfzeilen mit Kartenkennung
und Limittext, Fremdwährungszeilen mit gemeinsamem bzw. getrenntem
Währungs-/Kursumbruch. Wheel `portman_parsers-0.9.1-py3-none-any.whl`, SHA-256
`30393b62061cbd67fc63e4d60939b032009bfc344ef5770cae9bcf8e99b80504`.
Parsersuite: 368 bestanden; Ruff und `git diff --check` sauber. API 0.11 und
Schema 1.12.0 bleiben unverändert.

## Parser 0.10.0 – Kontoabschnitte und Vollständigkeit (4.17)

Parser 0.10.0 / API 0.12 / Schema 1.13.0 ergänzt `AccountSection`, führt
wiederholte Kontoidentitäten zusammen und verknüpft Geldbewegungen sowie
Abschnittsmeldungen. Ungelesene Betragszeilen und Saldenabweichungen werden
abschnittsbezogen ausgewiesen. Der lokale Vergleich mit 238 synthetisch
adressierten Originalreports gegen 0.9.1 ergab 0 Verschlechterungen und
89 Verbesserungen; Originalbelege und Hashzuordnungen bleiben außerhalb des
Repositories.

## Parser 0.10.1 – historische Finanzreport-Folgezeilen (4.18)

Aufbauend auf 0.10.0 hält der Finanzreport-Handler Buchungen im historischen
Typ-zuerst-Layout bis zur nächsten Buchung, zum Saldo oder zum Abschnittsende
offen. Nachfolgende Textzeilen bleiben dadurch im Buchungsausschnitt und werden
als strukturierter Verwendungszweck ausgegeben. Seitenköpfe werden beim
Zusammenführen übersprungen. Eine Gegenpartei wird weiterhin nur aus einem
explizit bezeichneten Feld übernommen. Der DTO-Vertrag bleibt unverändert:
API 0.12 / Schema 1.13.0.

Synthetische Prüfungen decken zwei Folgezeilen, Seitenumbruch, Saldoabschluss
und unveränderte Buchungen ohne Folgezeile ab. Vollständige Parsersuite,
Korpusvergleich, Lint und Wheel-Build sind für die Übergabe auszuführen.


## Parser 0.10.2 – vollständiger Abschnittsvertrag (4.17)

Parser 0.10.2 schließt den bankübergreifenden `AccountSection`-Vertrag für
Finanzreports ab. Übersicht und Umsatzteil derselben Karte werden zu einem
Konto zusammengeführt; unbekannte Kontobereiche und nicht verbrauchte Beträge
bleiben mit Abschnittsbezug sichtbar. Geldbewegungen und Saldenprüfungen sind
mit dem jeweiligen Abschnitt verknüpft. Der Registry-Schutz wandelt auch
`ValueError` aus dem comdirect-Finanzreporthandler in einen belegten
`HANDLER_EXCEPTION` um; fachliche `ValueError` anderer Parser bleiben wie
bisher sichtbar.

Synthetische Fälle decken die Layoutfamilien 2008, 2014, 2019 und 2026,
Mehrfachkarten, unbekannte Abschnitte, Betragsabdeckung, Limitzeilen, Salden
und JSON-Roundtrip ab. Vollständige Parsersuite: 381 Tests bestanden. Der
Korpusvergleich gegen Basis 0.9.1 wird mit dem finalen Wheel wiederholt und
anschließend hier protokolliert. API 0.12 / Schema 1.13.0 bleiben stabil.

## Parser 0.10.3 – comdirect-Finanzreports 2007–2026 (4.19 und 4.20)

Paket `0.10.3`, API `0.12`, Ergebnisschema `1.13.0` (unverändert; keine neuen
DTO-Felder). Umgesetzt im comdirect-Finanzreporthandler, jeweils mit synthetischen
Fixtures in `tests/unit/test_comdirect_finanzreport_420.py`:

- [x] **4.20 Punkt 1 – Belegausschnitt über Seitenwechsel:** Ein mehrzeiliger
  Ausschnitt, der nicht vollständig auf einer Seite steht, wird je Seite als eigene
  `Evidence` erfasst; Buchung und Geldbewegung verweisen auf alle Teile
  (`evidence_ids` in Seitenreihenfolge). Seitenrahmen („comdirect bank AG • 25449
  Quickborn …“, „Finanzreport Nr. … - Seite n“, „Kontonummer … / BLZ …“,
  „Umsätze (Fortsetzung)“) ist weder Buchungstext noch Ausschnitt. Ein nicht
  auffindbarer Ausschnitt verwirft den Beleg nicht mehr. Unvollständige Blöcke
  tragen ihre Zeilenfundstelle.
- [x] **4.20 Punkt 2 – Betrag direkt am Empfängertext:** Im Spaltenlayout
  2010–2014 wird ein führender vorzeichenbehafteter Betrag mit genau zwei
  Nachkommastellen („‹Betrag›VISA-…“, „-0,311.50% ENTGELT“, „-‹Betrag› MAIN ST“)
  als Buchungsbetrag gelesen, der Rest und die Folgezeilen bleiben Buchungstext.
  Beträge mit mehr als zwei Nachkommastellen werden nicht mehr gelesen.
- [x] **4.20 Punkt 3 – Buchungsbeginn nur am Datumspaar:** Zwei reine
  Datumszeilen beginnen nur dann eine Buchung, wenn eine Vorgangszeile folgt;
  sonst sind sie Text der laufenden Buchung.
- [x] **4.19 / 4.20 Punkt 4 – Kontoüberschrift nur am Abschnittskopf:** Konto-
  und Kartenüberschriften beginnen einen Abschnitt nur, wenn nach optionalen
  Limit-/Dispo-Kopfzeilen „Umsätze …“ oder der Tabellenkopf folgt. Innerhalb
  eines Abschnitts sind „VISA-KARTE NR. …“, „Girokonto“, „Uebertrag auf
  Tagesgeld PLUS-Konto“ und umbrochenes „PLUS-Konto“ Buchungstext. Kein
  Scheinkonto „Visa-Karte“ mehr (2007–2011: 0 Kreditkartenkonten).
- [x] **4.20 Punkt 5 – einzeiliges Depotbestandslayout 2008–2013:** „WKN Anzahl
  Kurs [EUR] Kurswert Kaufwert G/V“ mit Namen in der Folgezeile (auch ohne
  Währung bzw. mit „-----“ für unbekannten Kaufwert) wird als Depotsnapshot mit
  Feldfundstellen ausgegeben; „Gesamtkurswert“ mit Werten in derselben Zeile ist
  der Depotgesamtwert. Im Altlayout 2007–2009 enden Kontoabschnitte an
  „Depot/Depotbestand“, „Steuerübersicht“ bzw. „Aufgelaufene
  Zinsabschlagsteuer“; der Depotbestand wird dort ebenfalls als Snapshot
  geliefert. Steuerübersichtszeilen sind keine Buchungen.
- [x] **4.20 Punkt 6 – Visa-Abschnitte:** „Visa-Karte NNNN Saldo“ in der
  Kontoübersicht ist ein Übersichtssaldo der Karte, kein Abschnitt; „Visa-Karte
  NNNN Visa Limit“ mit getrennten Zeilen „EUR …/Woche“, „Verfügungslimit am
  Geldautomat“, „EUR …/Tag“ ist ein Kreditkartenabschnitt mit vierstelliger
  Kennung (`card_last_four` über `AccountSection`).
- [x] **4.20 Punkt 7 – Detailzeilen von Bargeldauszahlungen:** „GA NR… BLZ… 0“,
  „EUR x GEB.EUR y“, „KURS:“ bleiben Buchungstext. Im Spaltenlayout ist der Text
  nach Vorgang und Referenz jetzt als `purpose` (mit Fundstelle) verfügbar.
- [x] **4.20 Punkt 8 – `OVERVIEW_BALANCE_MISMATCH` 2014–2017:** Ursache am
  Nachbau geklärt: Der Übersichtssaldo einer Karte wurde aus der ersten
  Betragszeile der nächsten 20 Zeilen genommen (Buchungs- oder Kurswert). Jetzt
  nur aus der Kontoübersicht („Visa-Karte NNNN Saldo“) oder aus Kopfzeilen vor
  dem Tabellenkopf.
- [x] **Kontoübersicht 2026:** Übersichtsbetrag in eigener Zeile nach Konto- bzw.
  „Gesamtsaldo“-Zeile gilt als verbraucht (vorher `SECTION_UNCONSUMED_AMOUNT`).

**Korpusvergleich** (238 eindeutige Original-Finanzreports des Nutzers, lokal,
`portman-v10/scripts/parser_corpus.py`-Kennzahlen; 0.10.2 = Stand vor dieser
Änderung): gegenüber 0.10.0 und 0.10.2 je Beleg **0 Verschlechterungen**.

| Jahr | Ereignisse 0.10.0 / 0.10.2 / 0.10.3 | Abschnitte stimmig | ERROR | INCOMPLETE_BOOKING | HANDLER_EXCEPTION |
|---|---|---|---|---|---|
| 2007 | 141 / 150 / 150 | 29 / 36 / 36 | 9 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2008 | 241 / 242 / 242 | 27 / 36 / 36 | 11 / 4 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2009 | 248 / 314 / 314 | 30 / 35 / 36 | 39 / 23 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2010 | 76 / 45 / 335 | 26 / 13 / 36 | 38 / 39 / 0 | 0 / 0 / 0 | 0 / 6 / 0 |
| 2011 | 82 / 74 / 240 | 28 / 16 / 36 | 26 / 14 / 0 | 0 / 0 / 0 | 0 / 6 / 0 |
| 2012 | 114 / 90 / 332 | 33 / 24 / 45 | 32 / 28 / 1 | 18 / 0 / 0 | 0 / 4 / 0 |
| 2013 | 94 / 91 / 678 | 35 / 27 / 60 | 36 / 42 / 0 | 330 / 279 / 0 | 0 / 3 / 0 |
| 2014 | 228 / 356 / 569 | 42 / 42 / 55 | 34 / 25 / 0 | 111 / 54 / 0 | 0 / 2 / 0 |
| 2015 | 289 / 399 / 410 | 50 / 54 / 60 | 13 / 25 / 0 | 11 / 6 / 0 | 0 / 0 / 0 |
| 2016 | 391 / 415 / 415 | 57 / 60 / 60 | 3 / 3 / 0 | 3 / 0 / 0 | 0 / 0 / 0 |
| 2017 | 345 / 362 / 372 | 64 / 57 / 65 | 2 / 19 / 0 | 1 / 6 / 0 | 0 / 0 / 0 |
| 2018–2019 | 759 / 759 / 759 | 116 / 116 / 116 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2020 | 551 / 551 / 551 | 37 / 36 / 37 | 0 / 2 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2021–2022 | 1241 / 1241 / 1241 | 72 / 72 / 72 | 0 / 1 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2023 | 685 / 665 / 685 | 36 / 31 / 36 | 0 / 26 / 0 | 0 / 5 / 0 | 0 / 0 / 0 |
| 2024 | 662 / 662 / 662 | 36 / 36 / 36 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2025 | 650 / 644 / 650 | 36 / 32 / 36 | 0 / 11 / 0 | 0 / 4 / 0 | 0 / 0 / 0 |
| 2026 | 393 / 358 / 393 | 30 / 27 / 30 | 0 / 62 / 0 | 0 / 3 / 0 | 0 / 0 / 0 |
| gesamt | 7190 / 7418 / 8998 | 784 / 750 / 888 | 243 / 324 / 1 | 474 / 357 / 0 | 0 / 21 / 0 |

In 0.10.3 hat jeder Kontoabschnitt einen stimmigen Saldo (0 falsch, 0
unbekannt) bis auf einen begründeten Fall: Ein Kartenabschnitt eines Reports
2012 weist im Beleg selbst bei gleichem Alt- und Neusaldo genau eine
Abrechnungsbuchung aus; er bleibt als `HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED`
(Saldenabweichung) gemeldet, seine Buchung wird nicht ausgegeben.
`COMDIRECT_CARD_FX_DIRECTION_UNKNOWN` (Warnung, Punkt 9) tritt jetzt auch 2013
auf, weil die dortigen Fremdwährungsbuchungen erstmals gelesen werden.

**Bekannte Grenzen / V10-Folge:** Die neuen Depotsnapshots 2009–2013 enthalten
Positionen nur mit WKN. Ist das Instrument im V10-Profil nicht vorhanden, sperrt
die V10-Vorschau den Snapshot-Kandidaten („Instrument nicht eindeutig
zugeordnet“, V10-Code `UNKNOWN`) und damit die Übernahme dieser Reports. Das ist
eine V10-Entscheidung (Instrument anlegen oder Snapshot-Kandidat getrennt
behandeln), keine Parseränderung.

## Parser 0.11.0 – Vertragsprüfung 4.23–4.26 (13. November 2026)

Paket `0.11.0`, API `0.13`, Ergebnisschema `1.15.0` (additiv; `1.14.0` und älter bleiben über
`normalize_result_payload` lesbar). Synthetische Vertragstests: `tests/contract/test_payment_snapshot_contract.py`,
`tests/unit/test_baader.py::test_advance_tax_components_carry_own_evidence_and_cash_stays_expected`.

- [x] **4.23 Zahlungsstatus – Vertrag:** `CashStatus.UNKNOWN` ergänzt; `CashMovement.status_evidence_ids`,
  `booking_date`/`value_date` mit je eigener Evidenz (bekannter Wert ohne Fundstelle bzw. Fundstelle ohne Wert
  wird abgewiesen). Betrag (vorzeichenbehaftet = Richtung), Währung, `movement_type` und Gebühren/Steuern als
  eigene `FeeEvent`/`TaxEvent`-Details bestanden bereits.
  **Inventar Handlerausgaben:** `ACTUAL` – comdirect-Finanzreport/Kontoauszug, comdirect-Abrechnungen mit Konto
  und Buchung (ohne Storno/Korrektur ohne Datum), comdirect_pp-Umsatzzeilen, Bank of Scotland; `EXPECTED` –
  Baader (alle), ING Kauf/Verkauf/Dividende, FNZ-Umsatzabrechnung, Deka-Quartalsbericht, comdirect_pp-Abrechnung,
  comdirect-Korrekturen/Stornos ohne belegte Buchung. Die ursprüngliche Inventur erfasste keine Status-/Datumsevidenz;
  diese wird mit Parser 0.35.2 je Status und bei belegtem Buchungs-/Valutadatum durchgereicht.
- [x] **4.24 Baader-Depotübertrag:** seit Parser 0.12.0 `SecurityTransferDetails` mit separat belegter Richtung,
  Quell-/Zieldepot, ISIN, vorzeichenloser Stückzahl, Übertragstag und Referenz. Baader belegt Richtung aus dem
  Titel und das eigene Depot; nicht genannte Gegenstelle bleibt unbekannt. Regressionen decken Ein- und Ausgang ab.
- [x] **4.25 Snapshot-Vollständigkeit – Vertrag:** `DepotSnapshot.completeness` (`SnapshotCompleteness`
  `COMPLETE`/`INCOMPLETE`, sonst unbekannt) mit Pflichtfundstelle. Stichtag, Depotkennung, Positionen mit Kennung,
  exakter Stückzahl und optionaler Bewertung trugen bereits Einzelfeldbelege. Alle Handler lassen die
  Vollständigkeit vorerst unbekannt; die Befüllung (z. B. belegte Gesamtsumme über alle Positionen) ist je Layout
  ein eigener Schritt.
- [x] **4.26 Steuerinformation:** Baader-Steuerarten tragen Einzelbelege; Steuerjahr/Zufluss werden bei gedrucktem
  „Zahltag“ mit eigener Fundstelle geführt, andernfalls bleibt das Steuerjahr der Vorabpauschale unbekannt. Ein
  erwarteter Settlementbetrag behauptet keinen Buchungstag. `REVERSAL` plus stabile Belegreferenz kennzeichnet
  Stornos, ohne eine nicht gedruckte Originalverknüpfung zu erfinden. Ergänzende Topfstände liegen im bankneutralen
  `loss_offsets`-Schema (Parser 0.34.0).

Prüfung: Parsersuite 417 Tests (inkl. neuer Vertragstests) bestanden; Ruff sauber. Wheel `0.11.0` gebaut.

## Parser 0.11.1 – Snapshot-Vollständigkeit befüllt (4.25, 13. November 2026)

- [x] comdirect-Finanzreport, Deka-Quartalsbericht, Baader-Quartalsaufstellung/Jahresdepotauszug setzen
  `DepotSnapshot.completeness = COMPLETE`, Fundstelle ist die Gesamtwertzeile. Bedingung: ausgewiesener Gesamtwert =
  exakte Positionssumme (Deka/Baader brechen bei Abweichung ohnehin ab); bei comdirect zusätzlich keine unerkannte
  Positionszeile. Sonst bleibt die Aussage unbekannt (z. B. `DEPOT_TOTAL_MISMATCH`). `INCOMPLETE` gibt kein Handler aus,
  weil kein Layout eine Teilliste ausdrücklich ausweist.
- Lokaler Korpus (nur lesend, Kennzahlen): comdirect 183/183, Deka 35/35 (lose PDFs), Baader 13/13 Snapshots vollständig.
- Prüfung: Parsersuite 417 bestanden (neue Assertions in `test_deka.py`, `test_baader.py`,
  `test_comdirect_finanzreport_v10.py` inkl. Negativfall Summenabweichung); Ruff sauber; Wheel `0.11.1` gebaut.

## Parser 0.12.1 – Baader-Dividendenstorno ohne fest eingetragene Belegdaten (14. November 2026)

- [x] Die Tabelle `REVERSAL` im Baader-Plugin (ein geprüfter Echtbeleg mit Vorgangsnummer, Referenzen, ISIN, Stückzahl
  und Beträgen) ist entfernt; der Regressionstest nutzt nur synthetische Werte. Hinweis: Die Werte bleiben in der
  Git-Historie ab 0.7.0 enthalten; eine Historienbereinigung ist nicht erfolgt.
- [x] Ein Baader-Storno ergibt immer `REVERSAL` mit umgekehrter Geldbewegung und belegter Stückzahl in
  `reversal_details`. Der Beleg nennt keine Referenz des Originals; `reversal_of_event_id` bleibt daher leer (keine
  geratene Verknüpfung). Nicht geprüfte Stornos werden nicht mehr abgewiesen. V10 nutzt die Verknüpfung nur zur Anzeige.
- Lokaler Korpus (nur lesend): der einzige Baader-Dividendenstorno → `REVERSAL`, Belastung negativ, Stückzahl belegt,
  keine Validierungsbefunde.
- Prüfung: Parsersuite 432 bestanden; Ruff sauber; Wheel `0.12.1`.

## Parser 0.12.0 – Depotübertrag: Richtung und Gegenstellen (4.24, 14. November 2026)

- [x] Vertrag: `FinancialEvent.transfer_details` (`SecurityTransferDetails`) mit Richtung, Quell-/Zieldepot, ISIN,
  vorzeichenloser Stückzahl, Übertragstag und Referenz – jede Angabe optional mit eigener Fundstelle. Unbekannte
  Gegenstelle bleibt `UNKNOWN`; Richtung nie aus dem Vorzeichen; widersprechendes Stückvorzeichen, gleiche Quell-/
  Zieldepotkennung und Angaben ohne Fundstelle werden abgewiesen. Schema 1.16.0 (1.15.0 → `transfer_details: null`),
  API 0.14.
- [x] Baader `depotuebertrag`: Richtung aus dem Titel („Depoteinlieferung“/„Depotauslieferung“, eigene Fundstelle);
  das eigene Depot (Depot-Nr.) ist Ziel bzw. Quelle; die Gegenstelle nennt der Beleg nicht. Widersprüchliche Titel
  werden abgewiesen. Übertragstag = Valuta, Referenz = „EINLIEFERUNG-/AUSLIEFERUNG-…“.
- Fachliche Entscheidung V10 (V10-143, 14. November 2026): belegter einseitiger Eingang darf gespeichert werden; die
  Buchungsregel bleibt im Verbraucher.
- Lokaler Korpus (nur lesend): 1 Baader-Depoteinlieferung – Richtung INBOUND, Zieldepot, ISIN, Stückzahl, Übertragstag und Referenz belegt, Quelldepot unbekannt, keine Validierungsbefunde.
- Nicht übernommen: Tabelle „Berücksichtigte Anschaffungsgeschäfte“ (Anschaffungskosten der Einlieferung) – kein
  Vertragsfeld; nur bei konkretem V10-Bedarf.
- Prüfung: Parsersuite 432 bestanden (synthetische Vertrags- und Handlertests); Wheel `0.12.0`.

## Parser 0.11.2 – Baader-Steuerjahr und Zufluss (4.26, 13. November 2026)

- [x] Baader `dividende`/`vorabpauschale`: „Zahltag: TT.MM.JJJJ“ ergibt `accrual_date` und `tax_year` (Jahr des Zuflusses)
  mit eigener Fundstelle (`tax_accrual_date`), analog zur comdirect-Regel. Der „Zahlungszeitraum“ (Berechnungsjahr der
  Vorabpauschale) ist nicht das Steuerjahr. Ohne Zahltag bleibt das Steuerjahr der Vorabpauschale unbekannt; Dividenden
  behalten das bisherige Valutajahr ohne Fundstelle.
- [x] `TaxEvent.booking_date` bleibt unbekannt (Beleg nennt keinen Buchungstag); `value_date` = Valuta.
- Lokaler Korpus (nur lesend): 9 Vorabpauschalen, 49 Dividenden – alle mit belegtem Steuerjahr/Zufluss; Steuerjahr
  unverändert gegenüber 0.11.1. Kein Storno einer Vorabpauschale im Korpus.
- Nicht übernommen: Baader-Tabelle „Merkposten / Steuertöpfe vorher/nachher“ (nur einzelne Töpfe, `TaxYearState`
  verlangt alle Werte) und der Zahlungszeitraum (kein Vertragsfeld). Beides nur bei konkretem V10-Bedarf.
- Prüfung: Parsersuite bestanden; Ruff sauber; Wheel `0.11.2`.

## Parser 0.12.2 – ING-Jahresdepotauszug: Vollständigkeit der Depotliste (4.28, 15. November 2026)

- [x] ING `jahresdepotauszug` setzt `completeness = COMPLETE` mit der Gesamtkurswertzeile (und „Anzahl Posten“, falls
  ausgewiesen) als Fundstelle, wenn Gesamtkurswert und Positionssumme exakt übereinstimmen, Seitenüberträge und
  Postenanzahl stimmen und keine positionsähnliche Zeile („<Zahl> Stück …“) unerkannt blieb. Sonst bleibt die
  Vollständigkeit unbekannt; unerkannte Zeilen erscheinen als Warnung `ING_POSITIONSZEILE_UNERKANNT` mit Fundstelle.
  Bestehende Abbrüche (Summe > 0,005 abweichend, Postenanzahl, Übertrag) unverändert.
- Lokaler Korpus (nur lesend, Kennzahlen): 6 eindeutige Jahresdepotauszüge, alle `COMPLETE`, keine unerkannte
  Positionszeile; Kauf/Verkauf/Dividende unverändert erkannt (228/9/107).
- Prüfung: Parsersuite 438 bestanden (6 neue synthetische Fälle in `test_ing.py`); Ruff sauber; Wheel `0.12.2`.

## Parser 0.13.0 – Depotpositionen: zusätzlich belegte WKN (4.29, 15. November 2026)

- [x] Vertrag: `DepotPosition.security_wkn` optional, sechsstellig, mit Pflichtfundstelle; Widerspruch zu einer
  WKN-`security_id` wird abgewiesen. Schema 1.17.0 (1.16.0 → `security_wkn` unbekannt), API 0.15.
- [x] ING `jahresdepotauszug` (Fundstelle: ISIN-/WKN-Zeile) und Baader-Depotaufstellungen (Fundstelle: Positionszeile)
  befüllen die WKN. comdirect nennt je Position nur eine Kennung; Deka/FNZ keine WKN.
- Lokaler Korpus (nur lesend, Kennzahlen): ING 113, Baader 158 Positionen mit belegter WKN.
- Prüfung: Parsersuite 440 bestanden; Ruff sauber; Wheel `0.13.0`.

## Parser 0.14.0 – ING-Girokontoauszug (4.30, 15. November 2026)

- [x] Neuer Handler `user.ing-wertpapiere`/`girokontoauszug`: Konto (IBAN, Nummer, GIRO), Anfangs-/Endsaldo, je Buchungszeile
  `CASH_BOOKING` mit `ACTUAL`, Buchungstag, Valuta und vollständigem Text; Wertpapierzeilen mit ISIN und
  „WP-ABRECHNUNG“-Nummer als Referenz. Saldoabgleich über den gemeinsamen Kern (`BALANCE_MISMATCH`).
- Lokaler Korpus (nur lesend, Kennzahlen): 5 Auszüge, 742 Buchungen, alle Salden abgestimmt; übrige ING-Erkennung unverändert.
- Prüfung: Parsersuite 446 bestanden; Ruff sauber; Wheel `0.14.0`.

## Parser 0.15.0 – FNZ/finvesto buchungsfähig, Konto flex, Entgelte (4.34, 16. November 2026)

- [x] Vertrag: `CashMovement.settlement_route` (`EXTERNAL_TRANSFER`/`REINVESTMENT`/`ACCOUNT`, sonst unbekannt; Pflichtfundstelle)
  und `FinancialEvent.related_bank_reference` (im Beleg genannter Gegenvorgang; Pflichtfundstelle). Schema 1.18.0
  (1.17.0 → beide unbekannt), API 0.16.
- [x] FNZ `umsatzabrechnung`: „Ref. Nr.“ als `bank_reference` (`RECOGNIZED`); Kauf „aus Überweisung“ → `EXTERNAL_TRANSFER`,
  Zweck „vermögenswirksame Leistungen“ mit Fundstelle; Ausschüttung ↔ Wiederanlage wechselseitig verknüpft
  (`REINVESTMENT`), Fehler `FNZ_REINVESTMENT_LINK` bei fehlender, einseitiger oder betragsabweichender Gegenreferenz.
  Bestandsabschnitt gehört nicht mehr zum letzten Umsatz. Zahlungsstatus bleibt `EXPECTED`.
- [x] Entgelttabelle: nur belasteter Betrag `INCLUDED_IN_SETTLEMENT`; offene Forderung `INFORMATIONAL` + Warnung `FNZ_FEE_OPEN`;
  Summenfehler `FNZ_FEE_TABLE_MISMATCH`. Devisenkursmarge `INFORMATIONAL` (nie abgezogen).
- [x] Neuer Handler `fnz.finvesto`/`kontoauszug` („finvesto Konto flex“): Konto mit IBAN, Kontostand alt/neu; Auszüge mit
  Buchungszeilen brechen ab, bis ein echtes Layout geprüft ist.
- [ ] Verkauf: Zielkonto der Gutschrift und Depotführungsentgelt – kein Korpusbeleg; Verkauf nur synthetisch geprüft.
- Lokaler Korpus (nur lesend, Kennzahlen): 8 Umsatzabrechnungen, 3 Konto-flex-Auszüge erkannt; 14 Umsätze mit Referenz,
  3 Paare Ausschüttung/Wiederanlage verknüpft, 8 Käufe `EXTERNAL_TRANSFER`, keine Issues.

## Parser 0.14.1 – ING-Girokontoauszug: vollständiger Buchungsblock als Fundstelle (15. November 2026)

- [x] Fundstelle `booking` umfasst den ganzen Block (Buchungs-, Valuta- und Folgezeilen) statt nur der ersten Zeile; der
  Originaltext im Verbraucher enthält damit z. B. die ISIN der Dividendenzeile (V10-138).
- Prüfung: Parsersuite 447 bestanden; Ruff sauber; Wheel `0.14.1`.

## Parser 0.16.0 – ING-Depotübersicht als CSV (4.35, 18. November 2026)

- [x] `extraction.extract_csv`: UTF-8-CSV (BOM optional) als einseitiges Textdokument, `extraction_method = "csv_text"`.
- [x] Neuer Handler `user.ing-wertpapiere`/`depotuebersicht`: Depotstand je Position (Stück, Einstand, Kurs, Kurswert, G/V),
  `COMPLETE` nur bei exakter Summe zur Gesamtwertzeile; verschobene Spalten → `ING_CSV_LAYOUT_UNBEKANNT` ohne Werte.
- Lokaler Korpus (nur lesend, Kennzahlen): 133 Exporte, 129 vollständig, 2 Vollständigkeit unbekannt, 2 abgelehnt.
- Prüfung: Parsersuite 464 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.16.0`.

## Parser 0.17.0 – comdirect-Depotübersicht als CSV (4.36, 18. November 2026)

- [x] Handler `comdirect.finanzreport`/`depotuebersicht` (`plugins/comdirect_depot_csv.py`): Spalten über Kopfnamen, Zahlenformat je Datei,
  Depotnummer = Stammnummer der Kundennummer; `COMPLETE` bei exaktem Kaufwert und Depotwert bis ½ Cent Rundung je Position.
- Lokaler Korpus (nur lesend, Kennzahlen): 133 Exporte, 129 vollständig, 1 unbelegt, 3 abgelehnt (Seriennummer-Datum).
- Prüfung: Parsersuite 472 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.17.0`.

## Parser 0.18.0 – comdirect-Finanzreport: Buchungsart je Kontobuchung (4.37, 19. November 2026)

- [x] `plugins/comdirect.py` `_finanzreport_booking_type`: `CashMovement.movement_type` aus der belegten Vorgangsbezeichnung am Anfang
  des Buchungstexts plus Vorzeichen, in aktuellem und historischem Layout. Kupon/Ertrags-/Erträgnisgutschrift/Ausschüttung/Dividende
  (Gutschrift) → `DIVIDEND_CREDIT`; Wertpapierkauf/-bezug/Sparplan (Belastung) → `SECURITY_BUY`; „Wertpapiere“ → Kauf bzw. Verkauf nach
  Vorzeichen; Wertpapiereinlösung/-verkauf/Fälligkeit (Gutschrift) → `SECURITY_SELL`; Steuerverrechnung/Kapitalertragsteuer/
  Vorabpauschale/Soli/Kirchensteuer → `TAX_DEBIT`/`TAX_REFUND`; Sollzinsen (Belastung) → `INTEREST_DEBIT`; Storno → `REVERSAL`.
  Bezeichnung mit unpassendem Vorzeichen bleibt `OTHER`. Korrektur: historischer „Kontoabschluss“ mit Belastung ist nicht mehr
  `INTEREST_CREDIT`. Beträge, Daten, Referenzen und Wertpapierangaben unverändert.
- Lokaler Korpus (nur Kennzahlen, 226 comdirect-Finanzreports eines V10-Profils): `OTHER` 6.302 → 5.456; neu `SECURITY_BUY` 521,
  `DIVIDEND_CREDIT` 318, `INTEREST_DEBIT` 7, `REVERSAL` 4, `SECURITY_SELL` 2; `INTEREST_CREDIT` 55 → 49; übrige Arten unverändert.
- Prüfung: Parsersuite 474 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.18.0`.

## Parser 0.19.0 – ING-Girokontoauszug: weitere Buchungsarten (4.38, 19. November 2026)

- [x] `plugins/ing.py` `_giro_booking_type` (nur wenn `GIRO_TYPES` keine Art liefert): „Entgelt“ → `FEE_DEBIT`/`FEE_REFUND` nach
  Vorzeichen; „Gutschrift“, „Gehalt/Rente“ (Gutschrift) → `DEPOSIT`; „Storno“, „Retoure“ → `REVERSAL`; „Abschluss“ nur mit belegtem
  Text (Zinsen → `INTEREST_CREDIT`/`INTEREST_DEBIT`, Sollzinsen → `INTEREST_DEBIT`, Entgelt/Gebühr → `FEE_DEBIT`), sonst `OTHER`.
  Beträge, Daten, Gegenpartei und Verwendungszweck unverändert.
- Lokaler Korpus (nur Kennzahlen, 80 ING-Kontoauszüge eines V10-Profils): `OTHER` 340 → 10; neu `DEPOSIT` 294, `FEE_DEBIT` 32,
  `REVERSAL` 4; übrige Arten unverändert. Verbleibend `OTHER`: „Wertpapiergutschrift“ (9) und ein „Abschluss“ ohne Text.
- Prüfung: Parsersuite 475 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.19.0`.

## Parser 0.19.1 – ING „Wertpapiergutschrift“ (Nachtrag 4.38, 19. November 2026)

- [x] Nutzerentscheidung: „Wertpapiergutschrift“ ist der Verkaufserlös → Gutschrift `SECURITY_SELL`, Belastung bleibt `OTHER`.
- Prüfung: Parsersuite 475 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.19.1`.

## Parser 0.20.0 – ING-Ertragsgutschrift und einbehaltene KapSt in Dividenden (4.39, 19. November 2026)

- [x] `plugins/ing.py`: Titel „Ertragsgutschrift“ (Fondsausschüttung) über den Handler `dividendengutschrift`; Satz je Stück aus
  „Ertragsausschüttung per Stück“; Attribut `income_kind = ertragsausschuettung` mit Fundstelle.
- [x] Einbehaltene Steuern der Vorderseite („KapSt“, „Kapitalertragsteuer“, „Solidaritätszuschlag“, „Kirchensteuer“, auch „anteilig“ je
  Depotinhaber) als `TaxComponent` je Zeile; Fremdwährungs- und Zwischensummenprüfung berücksichtigen sie.
- Lokaler Korpus (nur Kennzahlen): 11 von 11 bisher abgelehnten ING-Ertragsgutschriften gelesen, ohne Hinweis; 170 ING-Dividenden-
  gutschriften weiter gelesen, davon 41 jetzt mit einbehaltener KapSt/Soli/KiSt (bisher fehlend).
- Prüfung: Parsersuite 477 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.20.0`.

## Parser 0.21.0 – Vorabpauschale ohne Belastung, Ertragsthesaurierung, Depotauszug per Datum, Bestandsveränderungen (4.40–4.42, 19. November 2026)

- [x] 4.40 ING `vorabpauschale`: Gesamtbetrag „zu Ihren Gunsten/Lasten“, Valuta ersatzweise Zahltag, Satz „per Stück … EUR“ oder nur
  „Vorabpauschale gem. … EUR x“; bei 0,00 keine Geldbewegung, `ADVANCE_TAX`-TaxEvent ohne Komponenten mit steuerpflichtigem Ertrag;
  negative Korrekturwerte behalten ihr Vorzeichen.
- [x] 4.40 comdirect `ertragsthesaurierung` (`user.comdirect-ertraege`): Ereignis `ACCUMULATION_NOTICE` ohne Geld.
- [x] 4.41 ING `jahresdepotauszug`: auch „Depotauszug per <Datum>“ als `DepotSnapshot`; unbekannte Zeilen lassen die Vollständigkeit offen.
- [x] 4.42 ING `bestandsveraenderung`: „Übertrag Eingang/Ausgang“ → `TRANSFER_IN/OUT` mit `SecurityTransferDetails` (eigenes Depot,
  ISIN, Stück, Datum, Auftragsnummer); „Umtausch …“ und „Wertpapier Eingang“ → `CORPORATE_ACTION_NOTICE` (nur Information).
- [x] 4.42 comdirect `depotausgang`: `TRANSFER_OUT` mit `SecurityTransferDetails`.
- Registry: 51 Handler, davon 44 implementiert.
- Lokaler Korpus (nur Kennzahlen): von 149 bisher abgelehnten Belegen werden 89 fehlerfrei gelesen (Thesaurierung 19, Vorabpauschale 21,
  Depotauszug 21, Ertragsgutschrift 11, Bestandsveränderung 14, Depotausgang 3); 60 weiter nicht erkannt.
- Prüfung: Parsersuite 484 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.21.0`.

## Parser 0.22.0 – ING-Ertragsabrechnung: Rückseite (4.43, 20. November 2026)

- [x] `plugins/ing.py` (`dividendengutschrift`): `taxable_amount` aus „KapSt-pflichtiger Kapitalertrag“, `exemption_order_used` mit Fundstelle aus „Mit Sparer-Pauschbetrag verrechnet“.
- [x] Nutzerentscheidung: vollständig verrechnet und kein Steuerabzug ausgewiesen → KapSt und Soli als belegte 0 (Fundstelle Verrechnungszeile); teilweise Verrechnung ohne Steuerzeile bleibt unbekannt.
- Lokaler Korpus (nur Kennzahlen): 181 ING-Dividendenbelege; 180 mit Grundlage, 136 mit verrechnetem Pauschbetrag, 130 mit Steuer 0, 43 mit Steuerabzug.
- Prüfung: Parsersuite 486 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.22.0`.

## Parser 0.23.0 – ING-Ertragsabrechnung: Ertrag brutto (4.44, 20. November 2026)

- [x] `gross_income` = Gesamtbetrag zu Ihren Gunsten + ausgewiesene KapSt/Soli/KiSt (EUR vor deutschen Steuern, wie comdirect „Zu Ihren Gunsten vor Steuern“).
- Lokaler Korpus: 177 von 181 ING-Dividendenbelegen mit Wert.
- Prüfung: Parsersuite 486 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.23.0`.

## Parser 0.24.0 – comdirect-Finanzreport: Tagesgeldzinsen (4.45, 20. November 2026)

- [x] Abgestimmter Zinsabschluss: `gross_income`/`taxable_amount` = Bruttozins, Steuerjahr und Zuflusstag = Abschlusstag.
- [x] Ohne Steuerzeile und Brutto = Netto: KapSt/Soli 0 mit Fundstelle Buchung.
- [x] Nutzerentscheidung: KapSt 0 → `exemption_order_used` = Bruttozins (abgeleitet); KapSt > 0 → unbekannt.
- Lokaler Korpus: 49 Zinsabschlüsse; 23 mit Brutto, 13 mit abgeleitetem Verbrauch, 10 mit KapSt > 0; 26 aus 2007–2013 (älteres Layout) unverändert.
- Prüfung: Parsersuite 487 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.24.0`.

## Parser 0.25.0 – ING-Vorabpauschale: Freistellungsverbrauch (4.46, 20. November 2026)

- [x] `vorabpauschale`: `taxable_amount`, `exemption_order_used` (aus „Mit Sparer-Pauschbetrag verrechnet“, Vorzeichen umgekehrt) mit Fundstelle, Steuerjahr und Zufluss = Zahltag/Valuta.
- Prüfung: Parsersuite 487 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.25.2` (Nachträge: Vorabpauschale 0,00 → Verbrauch belegt 0; ING-Dividende Zufluss = Valuta).

## Parser 0.26.0 – anrechenbare ausländische Quellensteuer (4.47, 20. November 2026)

- [x] API: `TaxEvent.creditable_foreign_tax` + `creditable_foreign_tax_evidence_ids` (optional); Schema `1.19.0`, `1.18.0` wird mit „unbekannt“ normalisiert; Fundstellenprüfung in `validation/consistency.py`.
- [x] ING `dividendengutschrift`: „Anrechenbare ausländische Quellensteuer x EUR“ der Rückseite.
- Prüfung: Parsersuite 488 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber; Wheel `0.26.0`.

## Parser 0.26.1 – ING-Abrechnung Gemeinschaftsdepot: anteilige Steuern (4.50, 23. November 2026)

- [x] `ing.py` `_taxes` (Kauf/Verkauf, Vorabpauschale, Steuerverrechnung) liest Steuerzeilen zeilenweise: „KapSt anteilig …“ wird als Kapitalertragsteuer erkannt, jede Zeile je Inhaber ist ein eigener Abzug.
- Vorher: nur das Wort „Kapitalertragsteuer“ und je Steuerart der erste Treffer; die übrigen Steuern landeten als „Provision“ in der Gebühr (Hinweis `ING_ENTGELT_UEBERNOMMEN`).
- Lokaler Korpus (nur Kennzahlen): 702 ING-Belege; geändert genau 2 Verkäufe aus dem Gemeinschaftsdepot (Gebühr jetzt die belegte Provision, KapSt/Soli je zweimal), Parse-Fehler unverändert 38.
- Prüfung: Parsersuite 490 bestanden (Versionstest nur mit installiertem Wheel grün); Ruff sauber.

## Parser 0.26.2 – comdirect-Finanzreport 2009: Lastschrift-ID ist keine Buchungsreferenz (4.51, 23. November 2026)

- [x] Historische Finanzreport-Layouts: Die Zeile „ID <Nummer> / <Nummer>“ einer Lastschrift ist eine wiederkehrende Gläubiger-/Kundenkennung (jeden Monat gleich) und wird nicht mehr als `bank_reference` gelesen; sie bleibt im Verwendungszweck.
- Lokaler Korpus (nur Kennzahlen): 1.430 comdirect-Belege; geändert genau 4 Lastschriften (Reports Februar/März 2009), Referenz jetzt `MISSING`; keine neuen Fehler.
- Prüfung: Parsersuite 491 bestanden; Ruff sauber.

## Parser 0.26.3 – ING: Depotposition ohne Kurs und Bezugsrechte aus Kapitalerhöhung (4.52, 4.53, 23. November 2026)

- [x] 4.52 Depotauszug: Eine Bestandszeile „<Stück> Stück <Name> Kurs fehlt“ ist eine Position mit belegter Stückzahl; Kurs, Kurswert, Währung und Kursdatum bleiben unbekannt. Die Liste ist vollständig, wenn die Summe der bekannten Kurswerte dem Gesamtkurswert entspricht und die belegte „Anzahl Posten“ passt; ohne Postenanzahl bleibt sie unbelegt.
- [x] 4.53 Bestandsveränderung: „Wertpapier Eingang“ mit Gattung „…Bezugsrechte“ und dem Satz „Bezugsrechte für die laufende Kapitalerhöhung eingebucht.“ → `RIGHTS_ALLOCATION` mit Stückbewegung (+); „Wertpapier Ausgang“ mit „…Bezugsrechte“ und „nicht ausgeübten Bezugsrechte wurde kein Erlös gezahlt. … wertlos ausgebucht.“ → `RIGHTS_EXPIRY` mit Stückbewegung (−). Keine Geldbewegung, keine Übertragsangaben. Split, Spin-off und Umtausch bleiben `CORPORATE_ACTION_NOTICE`.
- Lokaler Korpus (nur Kennzahlen): 1.192 ING-Belege; geändert genau 5 (Depotauszug per ‹Datum› in drei Kopien jetzt vollständig mit Bezugsrechte-Position ohne Kurswert; Ein- und Ausgang der Bezugsrechte); keine neuen Fehler.
- Prüfung: Parsersuite 493 bestanden; Ruff sauber.

## Parser 0.34.0 – Verlustverrechnung bankneutral, Steuerkorrektur, Vorabpauschale, Depotauszug ohne Kurs (4.55, 4.48, 4.62, Schema 1.22.0, 25. November 2026)

- [x] **4.55 Vertrag:** `ParsedDocument.loss_offsets` mit `LossOffsetStatement` (Bank, Quelle `LOSS_OFFSET`/`TAX_ADJUSTMENT`/`TAX_NOTICE_STATE`, Steuerjahr, Stichtag, Valuta, Referenz, Gegenkonto bzw. Depot), Topfständen `LossOffsetPotState` (vorher/nachher je `LossOffsetPot`: Verluste/Gewinne Aktien und allgemein, Salden, Quellensteuertopf, angerechnete Quellensteuer, negative Quellensteuer, freier Sparer-Pauschbetrag), Steuern `LossOffsetTax` je Art und Inhaber (vorher, nachher, Erstattung) und Erstattung gesamt. Nicht ausgewiesen = unbekannt. Ältere Nutzlasten bis 1.21.0 bleiben lesbar.
- [x] **ING-Verlustverrechnung** (Hauptbeleg, Handler `steuerverrechnung` ohne Depotnummer): Topfstände vor/nach, Steuern je Person vorher/nachher/Erstattung, Gesamterstattung; Prüfungen je Zeile (einbehalten − Steuerschuld = Erstattung) und Summe. Der Zusatzbeleg bleibt unerkannt (Einzelaufstellung).
- [x] **Baader-Steuerausgleichsrechnung** (neuer Handler `steuerausgleich`): Verrechnungstöpfe und bezahlte Steuern (vorher + Anpassung = nachher), Erstattung bzw. Nachbelastung je Steuerart und gesamt; Steuerjahr = Jahr des Belegs (nicht gedruckt).
- [x] **Jahresstand laut Mitteilung** im selben Schema: comdirect (Tabelle der Steuermitteilung), ING (Sparer-Pauschbetrag und Quellensteuertopf vor/nach Ertrag) und Baader („Merkposten / Steuertöpfe vorher – Erhöhung/Reduktion – nachher“, Ketten geprüft).
- [x] **comdirect-Steuerkorrektur Vorjahr** (neuer Handler `steuerkorrektur`, „Ermittelte Differenz Steuerbemessungsgrundlage“ ohne Titel „Steuerliche Behandlung“): Steuermitteilung mit Jahresstand; Stand zum Belegdatum. Die Differenzzeile gilt nicht als Bemessungsgrundlage.
- [x] **4.48:** ING-Vorabpauschale mit „Vorabpauschale gem. § 18 InvStG“ und Teilfreistellungssatz; Baader-Vorabpauschale mit Betrag vor Teilfreistellung nur bei einer einzelnen Zeile (Monatszeilen werden nicht addiert).
- [x] **4.62:** Baader-Depotauszug: Zeile „Kurs nicht vorhanden“ mit Stückzahl, Kurs und Kurswert unbekannt; jede Bestandszeile muss erkannt sein, sonst Fehler.
- Registry 58 Handler, davon 51 implementiert.
- Lokaler Korpus (nur Kennzahlen, 2.733 eindeutige Belege comdirect/ING/Baader, Vergleich 0.33.0 → 0.34.0): neu erkannt 11 ING-Verlustverrechnungen, 3 Baader-Steuerausgleiche, 2 comdirect-Steuerkorrekturen; 18 ING-Vorabpauschalen mit Aufschlüsselung; 1 Baader-Depotauszug mit 13 statt 12 Positionen; 617 Mitteilungen zusätzlich mit Jahresstand im neuen Schema; sonst unverändert, keine neuen Fehler.
- Prüfung: Parsersuite 522 bestanden; Ruff sauber.

## Parser 0.33.0 – Baader: Kapitalmaßnahmen und weitere Dividendentitel (4.61, 24. November 2026)

- [x] Neuer Handler `kapitalmassnahme` (Buchungsanzeige); Registry 56 Handler, davon 49 implementiert. Kein Schemawechsel.
- [x] „Split“: Aus- und Einbuchung desselben Wertpapiers mit „Verhältnis x : y“; beide Stückzahlen müssen exakt zum Verhältnis passen. `STOCK_SPLIT` mit dem Zugang (Einbuchung − Ausbuchung) als Stückbewegung, `ratio_held` = x und `ratio_received` = y − x (zusätzliche Stücke je x, wie bei ING) – abgeleitet aus dem belegten Verhältnis, Fundstellen Verhältnis und beide Buchungszeilen.
- [x] „Kapitalveränderung Bonusaktien“: Einbuchung auf den genannten Bestand im Verhältnis x : y → `STOCK_SPLIT` (Bestand × y ÷ x = Einbuchung, sonst Fehler). Fehlt die vollständige ISIN im Text, ist die WKN die Wertpapierkennung der Stückbewegung.
- [x] „Neuabrechnung mit Anschaffungskosten“ und „Anpassung steuerlicher Anschaffungskosten“ (auch STORNO): nur steuerliche Anschaffungskosten einer bereits gebuchten Einbuchung → `CORPORATE_ACTION_NOTICE` ohne Stücke. Storno eines Splits/einer Bonuseinbuchung wird abgelehnt (Abgleich mit dem Original nötig).
- [x] Handler `dividende` erkennt zusätzlich „Dividende AbzStEntModG“, „Dividende § 27“, „Anpassung Quellensteuer auf …%“ und „Neuabrechnung wegen fehlender Kapitalertragsteuer“ (jeweils auch STORNO); Auswertung unverändert.
- [x] Die Texte der Buchungsanzeigen haben teils keine Wortabstände („KapitalveränderungBonusaktien“, „EinbuchunginDepot…per…“); die Muster lassen Leerraum optional zu.
- Lokaler Korpus (nur Kennzahlen): 14 bisher nicht erkannte Baader-Ereignisbelege jetzt erkannt und validiert (1 Split, 2 Bonusaktien, 2 Anschaffungskosten-Hinweise, 7 Dividenden, 2 Stornos); die Zugänge stimmen mit den Depotauszügen (Split 1,753 → 17,53; Bonus 7 → 21).
- Prüfung: Parsersuite 516 bestanden; Ruff sauber.

## Parser 0.32.0 – Baader: Kontoauszug des Verrechnungskontos (4.60, 24. November 2026)

- [x] Neue Handler `periodenkontoauszug` („Perioden-Kontoauszug: EUR-Konto“) und `tageskontoauszug` („Tageskontoauszug: EUR-Konto“) im Plugin `baader.pdf`; Registry 55 Handler, davon 48 implementiert. Kein Schemawechsel.
- [x] Jede Buchung `CASH_BOOKING` mit tatsächlicher Geldbewegung (`ACTUAL`), Buchungstag und Valuta; Belastung, wenn hinter dem Betrag ein eigenes „-“ steht. Konto über IBAN und Kontonummer, Anfangs- und Endsaldo („Kontostand in EUR am …“) als `AccountBalance` – den Abgleich prüft der Kern.
- [x] Zwei Textlagen derselben Auszüge (eine Angabe je Zeile bzw. eine Buchung je Zeile) werden auf eine Form zurückgeführt; die Fundstelle ist jeweils der Originalblock.
- [x] Buchungsarten: Kauf/Verkauf → `SECURITY_BUY`/`SECURITY_SELL`; Gutschrift und „Lastschrift aktiv“ (Einzug Sparplan) → `DEPOSIT`; Coupons/Dividende → `DIVIDEND_CREDIT`; Storno → `REVERSAL`; Vorabpauschale → `TAX_DEBIT`; Steuerausgleich nach Vorzeichen `TAX_REFUND`/`TAX_DEBIT`; Krypto-Kauf bleibt `OTHER`. ISIN und Vorgangs-Nr. (ohne Präfix und führende Nullen, wie in der Wertpapierabrechnung) als Bankreferenz.
- Lokaler Korpus (nur Kennzahlen): 398 Auszugsdateien, 199 eindeutig (37 Periodenauszüge 08/2023–09/2026 als lückenlose Saldenkette, 162 Tagesauszüge); alle 199 erkannt, validiert und mit aufgehender Saldogleichung.
- [x] Korrektur zu 0.30.0 (4.58): comdirect-Wertpapierabrechnungen mit eigenem Steuerabschnitt „Steuerliche Behandlung: Geschäftsvorgang Nr. …“ (‹Wertpapier›-Käufe) wurden als `geschaeftsvorgang_steuer` erkannt; enthält der Beleg „Wertpapierkauf“/„Wertpapierverkauf“, bleibt es Kauf/Verkauf. Lokaler Korpus: 22 Kaufabrechnungen wieder `wertpapierkauf`, die eigenständige Steuermitteilung (2022) unverändert. Der Korpusvergleich zu 0.30.0 hatte nur den Steuermitteilungsordner erfasst.
- Prüfung: Parsersuite 511 bestanden; Ruff sauber.

## Parser 0.31.0 – ING: Umtausch Ein-/Ausgang mit Verhältnis (4.59, Schema 1.21.0, 24. November 2026)

- [x] `CorporateActionType.EXCHANGE`; `CorporateActionDetails.target_security_wkn` (+ Fundstelle) nur beim Umtausch. Ein Ereignis mit Umtausch-Details darf genau eine negative Stückbewegung tragen (Ausgang); sonst genau eine positive. Ältere Nutzlasten (bis 1.20.0) werden um das Zielfeld ergänzt.
- [x] ING „Umtausch Ausgang“ → `EXCHANGE_OUT` mit Verhältnis und Ziel-WKN; „Umtausch Eingang“ → `EXCHANGE_IN` mit Verhältnis und Quell-WKN. Ohne Verhältnissatz bleibt es `CORPORATE_ACTION_NOTICE`.
- Lokaler Korpus (nur Kennzahlen): 1.199 ING-Belege; geändert genau 18 (Umtauschbelege 2023–2026 inkl. Kopien), keine neuen Fehler. Ein Eingang nennt ein Verhältnis, das nicht zu den Stückzahlen passt (20:1 statt 10:1); der Parser gibt es unverändert weiter, V10 bucht dann nicht.
- Prüfung: Parsersuite 507 bestanden; Ruff sauber.

## Parser 0.30.0 – comdirect: Steuermitteilung „Geschäftsvorgang Nr. …“ (4.58, 24. November 2026)

- [x] Neuer Handler `geschaeftsvorgang_steuer` (Titel „Steuerliche Behandlung: Geschäftsvorgang Nr. … vom …“), Steuermitteilung zu einer Neuabrechnung nach Storno; gelesen wie die übrigen Steuermitteilungen (`TAX_NOTICE` ohne Geld). Registry 53 Handler, davon 46 implementiert.
- Lokaler Korpus: genau ein Beleg mit diesem Titel (Dividende 2022, Neuabrechnung ohne Steuerabzug).
- Prüfung: Parsersuite 505 bestanden; Ruff sauber.

## Parser 0.29.0 – comdirect: Steuermitteilung „Änderung Freistellungsauftrag“ (4.57, 24. November 2026)

- [x] Neuer Handler `freistellungsauftrag_aenderung` (Titel „Steuerliche Behandlung: Änderung Freistellungsauftrag vom …“); Registry 52 Handler, davon 45 implementiert.
- [x] `TAX_NOTICE` ohne Geld- und Stückbewegung (die Gutschrift bucht der Konto-/Finanzreport). Steuerart `TAX_REFUND`, wenn „erstattete Steuern“ ausgewiesen sind; Steuerbestandteile bleiben vorzeichenlos, `actually_withheld_tax` ist negativ (Erstattung). In Anspruch genommener Freistellungsauftrag, Bemessungsgrundlagen, Jahresstand, Steuerjahr/Zufluss und Valuta wie bei den übrigen Steuermitteilungen.
- Lokaler Korpus (nur Kennzahlen): unter den comdirect-Steuermitteilungen trägt genau ein Beleg diesen Titel (2022, Erstattung ‹Betrag›, Freistellungsauftrag ‹Betrag›; Jahresstand 30,00 → ‹Betrag› verfügbar).
- Prüfung: Parsersuite 504 bestanden; Ruff sauber.

## Parser 0.28.0 – ING: Extra-Konto-Jahresauszug (4.56, 24. November 2026)

- [x] Handler `girokontoauszug` erkennt auch „Extra-Konto Nummer …“ mit Jahresauszug „Kontoauszug JJJJ“; Konto als `TAGESGELD`, Kontoname „Extra-Konto“. Kein neuer Handler.
- [x] Die Zinsabschlusstabelle nach „Abschluss für Konto …“ ist Erläuterung, keine Buchung; die Formularkennung `…EXMU…_T` gehört nicht zum Verwendungszweck.
- [x] Buchungsarten: „Lastschrift-Einzug“ mit Gutschrift → `DEPOSIT`; „Zinsertrag“ → `INTEREST_CREDIT`; Kapitalertragsteuer/Solidaritätszuschlag/Kirchensteuer → `TAX_DEBIT` bzw. `TAX_REFUND`.
- Lokaler Korpus (nur Kennzahlen): 1.199 ING-Belege; neu erkannt 7 Extra-Konto-Auszüge ohne Hinweise; ein Girokontoauszug verliert eine falsche Meldung `ING_BUCHUNGSZEILE_UNERKANNT` (Zinsabschlusszeile), Buchungen unverändert.

## Parser 0.27.0 – ING: Aktiensplit und Spin-off mit belegtem Verhältnis (4.54, Schema 1.20.0, 23. November 2026)

- [x] Vertrag: `FinancialEvent.corporate_action_details` (`CorporateActionDetails`, `CorporateActionType` STOCK_SPLIT/SPIN_OFF) mit Verhältnis `ratio_held : ratio_received` („für ratio_held Stück des Bestands werden ratio_received Stück eingebucht“), Bestandsstichtag und Quellwertpapier; jede Angabe mit eigener Fundstelle, sonst unbekannt. Ein Ereignis mit Details trägt genau eine positive Stückbewegung und keine Geldbewegung. Ältere Nutzlasten normalisieren das Feld auf `null`.
- [x] ING „Wertpapier Eingang“ mit genau einer Position: „Die Gesellschaft hat einen Aktiensplit durchgeführt.“ bzw. „Für o.g. Wertpapiergattung wurde ein Split durchgeführt.“ plus „Das Splitverhältnis lautet|ist a:b auf Ihren Bestand vom TT.MM.JJJJ.“ → `STOCK_SPLIT`; „Die Gesellschaft hat einen Spin-off durchgeführt.“ plus „Die Einbuchung erfolgte i.V. a:b auf Ihren Bestand in der WKN XXXXXX.“ → `SPIN_OFF`. Ohne belegtes Verhältnis, bei Ausgang oder Umtausch bleibt es `CORPORATE_ACTION_NOTICE`. Der Parser prüft die Stückzahl nicht gegen einen Bestand.
- Lokaler Korpus (nur Kennzahlen): 1.192 ING-Belege; geändert genau 4 (Aktiensplit 2020, Spin-off 2021, Split 2025 in zwei Kopien); keine neuen Fehler.
- Prüfung: Parsersuite 502 bestanden; Ruff sauber.

## Parser 0.34.2 – Depotkursfelder und Summenwährungen (4.37, API 0.17, Schema 1.23.0, 27. November 2026)

- [x] `DepotPosition.entry_price` und `entry_price_currency` erhalten den separat gedruckten Einstandskurs und seine Fundstelle. ING liest den Einstandskurs aus der CSV; comdirect unterstützt die historische Spalte „Kaufkurs in EUR“.
- [x] Kurswährung wird als eigenes optionales Feld geführt. ING akzeptiert getrennte Kurs- und Marktwertwährungen; comdirect gibt Kurse in der ausgewiesenen Währung weiter.
- [x] Summenprüfung: ING vergleicht die Währung der Einstandssumme mit den Positionswährungen; doppelte comdirect-Depot-/Kaufwertzeilen verhindern die Vollständigkeitsbestätigung.
- Prüfung: ParserLab 527 Tests bestanden. Das V10-Wheel wurde unter `portman-v10` installiert; 14 CSV-, Report-, Konflikt- und Wiederimporttests bestanden.

## Parser 0.35.0 – FNZ-/BoS-/pbb-Aufträge und Übergabeprüfung (27. November 2026)

- [x] **4.31 FNZ-Depotauszug:** expliziter Stichtag und Vollständigkeit stehen im Parser; 0.35.0 als Wheel gebaut und in V10 installiert. `fnz.finvesto/depotauszug` ist in V10 für Depot-Snapshots freigegeben. Parser- und Zieltests bestanden.
- [x] **4.32 Bank of Scotland:** mehrzeilige Buchungszeilen, Leer-Auszüge und semantische Vorzeichenbehandlung umgesetzt. 20 Unit-Tests bestanden. Im lokalen Korpus 30 von 30 erkannten Auszügen saldenstimmig; 45 weitere Dateien sind andere Belegarten.
- [x] **4.33 pbb direkt:** neues Plugin `user.pbb-direkt` mit Kontoauszug, Rechnungsabschluss, Steuerbescheinigung, Steuerreport, Steueroptimierung und Informationsdokument. Alle 24 bereitgestellten PDFs werden erkannt und geparst. Bewegungen und Salden erhalten Saldoabgleich; Tax-/Fee-Komponenten werden mit Quellenbelegen an V10 übergeben. Das alte `pbb_direkt`-Modul bleibt als Legacy-Eintrag gesperrt.
- [~] **4.34 FNZ-Umsatzabrechnung:** Punkte 1–6 umgesetzt. Punkte 7 (Verkauf mit benanntem Zielkonto) und 8 (Depotführungs-/Jahresentgelt) bleiben Wiedervorlage, da der lokale Korpus keinen eindeutigen Beleg enthält. Konto-flex-Buchungszeilen sind mit zwei echten FNZ-Belegen umgesetzt und an V10 übergeben; Abweichende Saldenbewegungen werden abgewiesen.
- [x] **4.48 ING-/Baader-Vorabpauschale:** parserseitig in 0.34.0 umgesetzt und durch die 0.35.0-ParserSuite abgedeckt.
- [~] **4.49 FNZ-Vorabpauschale:** Steuerbescheinigungs-Handler, Feldfundstellen und V10-Informationsübergabe sind umgesetzt. Zwei eindeutige Archivbelege mit positionellem Betrag wurden verarbeitet. Ein „Verkauf wegen Vorabpauschale“ ist im bereitgestellten Korpus nicht sicher belegt; der Stückabgang samt Steuerbelastung ist deshalb Wiedervorlage bis ein passender Online-Auszug vorliegt.
- **Paket:** 0.35.1; API 0.17 und Schema 1.23.0 unverändert. Wheel `dist/portman_parsers-0.35.1-py3-none-any.whl`, SHA-256 `0bd432f0060349de3404eb429dc8604bdcf8218b3620058ec9cdd7a5e462cb8d`.
- **Prüfung:** ParserSuite 541 bestanden; Ruff sauber. V10-Zieltests PBB-/FNZ-Handoff und Bankkontext: 17 bestanden. Die komplette V10-Suite ergab 1.015 bestanden, 4 übersprungen und 39 fehlgeschlagen. Mehrere Fehler erwarten im Arbeitsbaum Migration 0059, obwohl Migration 0060 bereits vorhanden ist; weitere betroffene Fälle werden in V10 als offene Testabweichungen geführt.

## Parser 0.35.2 – Zahlungsstatusbelege und verlustfreie V10-Vorschau (27. November 2026)

- [x] **4.23 Cash-Evidence:** `ACTUAL`/`EXPECTED`-Status erhält bei den unterstützten Handlern eine Statusfundstelle; aus dem Beleg stammende Buchungs-/Valutadaten tragen ihre jeweils eigene Fundstelle. BoS, PBB, Baader, ING, FNZ, Deka und comdirect-Varianten wurden abgedeckt. `UNKNOWN` bleibt ohne erfundene Evidenz.
- [x] **4.24/4.26 Nachprüfung:** Transferdetails enthalten Richtung/Gegenstellen weiterhin getrennt und mit Einzelbelegen; Baader-Steuerkomponenten, Zuflussjahr/-datum und erwartete Settlementsemantik werden mit den jeweiligen Quellen transportiert. Statusdokumentation der älteren Parserstände bereinigt.
- [x] **V10-Übergabe:** `PreviewMovement` und JSON-Codec bewahren Statusfundstellen sowie Buchungs-/Valutadatum und ihre Belege. SQLite-Speichertest beweist Parser → Adapter → Vorschau-JSON → SQLite → erneutes Laden ohne Verlust dieser Felder.
- **Paket:** 0.35.2, API 0.17, Schema 1.23.0. Wheel `dist/portman_parsers-0.35.2-py3-none-any.whl`, SHA-256 `94727d778ed890ff56524f45dfad2b153ccceda6aebf8398d2d1681e18f0cc57`.
- **Prüfung:** ParserSuite 541 bestanden; Ruff sauber. V10-Zieltests (PBB-/FNZ-Handoff, Snapshot und Bankkontext) 17 bestanden; Ruff sauber.
- [~] **Wiedervorlage – FNZ-Belegabhängige Fälle:** 4.34 Verkauf mit benanntem Zielkonto und Depotführungs-/Jahresentgelt: kein verifizierbarer Beleg im Material. Konto-flex: 2 echte Belege umgesetzt und an V10 übergeben; 28 Konto-/Saldoauszüge bleiben verarbeitet. Acht ältere Umsatzabrechnungen (4 ohne erkannten Umsatzmarker, 4 ohne eindeutige Referenz/Wertpapierzeile) bleiben bis zur Layoutklärung zurückgestellt; keine automatische Buchungsfreigabe. 4.49 Online-Verkauf wegen Vorabpauschale bleibt bis zu einem passenden Beleg zurückgestellt.
- **FNZ-Korpus-Neuabgleich:** Ordner plus ZIP-Belege, SHA-256 dedupliziert: 151 eindeutige PDFs; Handlerzählung: 30 Kontoauszug, 39 Umsatzabrechnung, 20 Depotauszug, 2 Vorabpauschale, 50 ohne passenden Handler; ursprünglich 10 Parserfehler: 2 Konto-flex-Layouts und 8 Umsatzabrechnungen. Die zwei Konto-flex-Belege sind inzwischen umgesetzt, saldoabgeglichen und im V10-Importpreview geprüft; 8 Umsatzvarianten bleiben Wiedervorlage. 113 zusätzliche Dateien waren Duplikate. Keine Kontodaten oder Buchungswerte in die Statusdatei übernommen.

## Parser 0.35.3 – FNZ-Konto-Flex-Buchungszeilen (27. November 2026)

- [x] Zwei reale FNZ-Konto-Flex-Auszüge liefern tatsächliche Geldbewegungen mit Typ, Betrag, Buchungs-/Valutadatum, Kontokennung und Fundstellen. Die Summe der Bewegungen muss der Saldoänderung entsprechen; andernfalls wird der Beleg mit `FnzFinvestoParseError` abgewiesen.
- [x] V10-Adapter übernimmt die Buchungen; leere FNZ-Kontoauszüge bleiben Informationsbelege. Die Saldenprüfung ist für FNZ-Kontoauszüge freigeschaltet.
- **Prüfung:** FNZ-Parser 22 Tests bestanden; Ruff sauber. V10-FNZ-Importübergabe 7 Tests bestanden (Buchungsdaten, Kontozuordnung, Fundstellen und Saldenprüfung enthalten).
- **Paket:** 0.35.3, API 0.17, Schema 1.23.0. Wheel SHA-256 `6b1d3054b7a31889be3ffd81144196814ac90fdec0eee9deac64f06225ae245e`. V10 lokaler Parser-Pin auf 0.35.3 aktualisiert.
- **Wiedervorlage:** acht ältere FNZ-Umsatzvarianten, FNZ-Verkauf mit belegtem Zielkonto, Depotführungs-/Jahresentgelt und Online-Verkauf wegen Vorabpauschale; es fehlen eindeutige Beleglayouts. ING-/Baader-Neueinlesen im Nutzerprofil bleibt ebenfalls gezielte Wiedervorlage (V10-222).

## Parser 0.35.4 – ING-Depotübersicht (CSV): Gleitkommareste (29. November 2026, Auftrag 4.63)

- [x] `csv_number`: Dezimaltext mit mindestens 16 signifikanten Ziffern, der nach exakter Dezimalrundung auf 15 signifikante Ziffern höchstens 12 behält, gilt als Gleitkommarest des Exports und wird durch den gerundeten Wert ersetzt (z. B. `0.12345000000000003` → `0.12345`). Echte lange Zahlen bleiben unverändert; keine feste Stellenzahl.
- [x] Gilt für Stück, Einstandskurs, Einstandswert, Bewertungskurs, Kurswert, Gewinn/Verlust und Depot-Gesamtwert; Vollständigkeitsprüfung mit den bereinigten Werten. Je bereinigtem Feld ein Hinweis `ING_CSV_GLEITKOMMAREST_BEREINIGT` (INFO); die Fundstelle bleibt die unveränderte Exportzeile.
- **Prüfung:** ING-CSV-Tests 21 bestanden (neu: Zahlenregel, bereinigte Stück-/G/V-/Gesamtwerte mit Hinweisen, echte lange Stückzahl ohne Hinweis); Parsersuite 552 bestanden; Ruff sauber. Lokaler Korpus: zwei Exporte mit Hinweis, beide vollständig.
- **Paket:** 0.35.4, API 0.17, Schema 1.23.0 (unverändert). Wheel SHA-256 `a41e25d4dd09c5f6bc4837c9db47f804ca2e44673e0eb2568095926bc753aae6`. V10 lokaler Parser-Pin auf 0.35.4 aktualisiert; V10 lässt reine INFO-Hinweise beim Depotbestand nicht mehr sperren.

## Parser 0.35.5 – FNZ/finvesto-Depotauszug: Stichtag aus Berichtszeitraum, Entgeltverkauf (2. Dezember 2026, Auftrag 4.64)

- [x] Stichtag des FNZ-/ebase-Depotauszugs aus „für den Zeitraum vom ‹Datum› bis ‹Datum›“ (Bis-Datum), auch in der wortweise zerlegten Textlage 2026; Fundstelle ist die Zeitraumangabe. Bisherige Stichtagszeilen haben Vorrang; ohne beides bleibt `FNZ_DEPOT_AS_OF_MISSING`.
- [x] Bestandsabschnitt endet ohne Depotgesamtwert am Schutzhinweis bzw. an „Depotauszug-Nr.“; Fußzeilen sind keine Positionszeilen. VL-Sperrhinweise („Bis ‹Datum› sind ‹Anteile› Anteile … gesperrt“) sind keine Position und keine eigene Menge (kein Hinweis je Position ausgegeben).
- [x] Vollständigkeit: mit Depotgesamtwert wie bisher nur bei exakter Summe `COMPLETE`. **Befund:** In den vorliegenden Auszügen fehlt der Depotgesamtwert genau dann, wenn nur eine Position besteht. **Nutzerentscheidung 2. Dezember 2026 („als vollständig“):** Ohne Gesamtwert gilt ein Auszug mit genau einer erkannten Position, ohne unerkannte Positionszeile und mit belegtem Abschnittsende (Schutzhinweis bzw. „Depotauszug-Nr.“) als `COMPLETE`; Fundstelle der Vollständigkeit ist das Abschnittsende, Hinweis `FNZ_DEPOT_SINGLE_POSITION_COMPLETE` (INFO). Der Gesamtwert bleibt unbekannt (nicht nachgerechnet). Mehrere Positionen ohne Gesamtwert oder offenes Abschnittsende bleiben unbekannt (`DEPOT_TOTAL_MISSING`).
- [x] Umsatzabrechnung: „Entgeltbelastung Verkauf …“ (Anteilsverkauf zur Begleichung des VL-Vertragsentgelts) wird nicht mehr als Kundenverkauf erkannt und bricht nicht mehr ab; je Vorkommen Hinweis `FNZ_FEE_SALE_UNSUPPORTED` (WARNING) mit Fundstelle, kein Ereignis. Der Stückabgang fehlt damit weiterhin – fachliche Abbildung (Verkauf mit Entgelt in Höhe des Erlöses) ist eigener Auftrag.
- **Korpus (151 eindeutige FNZ-PDFs, lesend):** 123 unverändert; 20 Depotauszüge liefern jetzt einen vollständigen Bestand (5 mit Gesamtwert, 15 Einzelposition); 8 frühere Abbrüche enden mit `FNZ_FEE_SALE_UNSUPPORTED`; keine Verschlechterung. Nicht erkannt bleiben 5 Konto-flex-Kontoauszüge 2026 (zerlegte Textlage: IBAN und Salden getrennt) und 2 Eröffnungsanträge.
- **Prüfung:** FNZ-Tests 31 (neu 9: Einzelposition vollständig, mehrere Positionen/offener Abschnitt/unerkannte Zeile ohne Gesamtwert unbekannt, Zeitraum einzeilig/zerlegt, mit/ohne Gesamtwert, Summenabweichung + unerkannte Zeile, VL-Sperre, Fußzeile, fehlender Zeitraum, Entgeltverkauf allein und neben Kauf, Umsatzabrechnung ohne Inhalt); Parsersuite 561 bestanden; Ruff sauber.
- **Paket:** 0.35.5, API 0.17, Schema 1.23.0 (unverändert).

## Parser 0.35.6 – finanzen.net-zero-Depotübersicht (CSV) (2. Dezember 2026, Auftrag 4.65)

- [x] Neuer Handler `baader.pdf` / `zero_depotuebersicht` („finanzen.net zero Depotübersicht (CSV)“, Modul `plugins/baader_zero_csv.py`). Erkennung allein an der vollständigen Kopfzeile `Name;ISIN;WKN;Art;Anzahl;Verfügbar;Kaufkurs;Kaufwert;Kurs;Kurszeit;Kursdatum;Wert;Erfolg [%];Erfolg [EUR];Notiz`; Krypto-Export (ohne WKN) und Orderliste werden nicht erkannt. Abweichender Aufbau wird damit nicht erkannt statt mit `ZERO_CSV_LAYOUT_UNBEKANNT` gemeldet.
- [x] Felder je Zeile: Anzahl (nicht „Verfügbar“) = Stück, Kaufkurs, Kaufwert, Kurs, Kursdatum, Wert, Erfolg [EUR], alle in EUR; „Erfolg [%]“ wird nicht gelesen. Bank „Baader Bank“, Depotnummer unbekannt; Gesamtwert unbekannt (keine Summenzeile).
- [x] **Nutzerentscheidung 2. Dezember 2026:** Stichtag aus dem Dateinamen `ZERO-pos-TT.MM.JJJJ.csv` (Fundstelle: Dateiname, `source_ref` `filename`); sonst `ZERO_CSV_DATUM_UNBEKANNT` (ERROR, kein Bestand). Ohne Summenzeile ist die Liste `COMPLETE`, wenn alle Zeilen erkannt sind, keine ISIN doppelt ist und je Zeile |Anzahl × Kurs − Wert| ≤ 0,01 und |Wert − Kaufwert − Erfolg| ≤ 0,01; Fundstelle der Vollständigkeit ist die Kopfzeile.
- [x] Hinweise: `ZERO_CSV_ZEILE_UNERKANNT` (WARNING, nicht vollständig), `ZERO_CSV_WERT_ABWEICHEND` (WARNING, nicht vollständig), `ZERO_CSV_ISIN_DOPPELT` (ERROR, kein Bestand).
- **Korpus (lokal, lesend):** zwei zero-Depotexporte je 14 Positionen `COMPLETE` ohne Hinweis; zwei Krypto-Exporte und eine Orderliste nicht erkannt. Baader-PDFs unberührt (Erkennung verlangt die CSV-Kopfzeile als erste Zeile).
- **Prüfung:** zero-CSV-Tests 8 (vollständig mit Dateinamensdatum, Bruchstücke mit 3 und 8 Nachkommastellen, negativer Erfolg und JSON-Rundlauf, Dateiname ohne/ungültiges Datum, Zeilenprüfung über/unter einem Cent, unerkannte Zeile, doppelte ISIN, Krypto-/Orderexport nicht erkannt); Handlerzahl 66 (59 implementiert); Parsersuite 569 bestanden; Ruff sauber.
- **Paket:** 0.35.6, API 0.17, Schema 1.23.0 (unverändert). Wheel SHA-256 `6f1aee6153048112ff84bb96a8bb1eac8c017e030236177cfe1f5c59e27e7e35`.

## Parser 0.36.0 – Renault Bank direkt: verschlüsselte PDFs, Kontoauszug, Festgeld-Zinsmitteilung (2. Dezember 2026, Auftrag 4.66)

- [x] **Extraktion:** Verschlüsselte PDFs öffnen zuerst mit dem übergebenen, sonst mit leerem Benutzerkennwort (reine Rechtebeschränkung). `PasswordProtectedPdfError` nur, wenn keines öffnet; ein falsches Kennwort bei echtem Benutzerkennwort bleibt ein Fehler. AES (pypdf ohne `cryptography`: `DependencyError`) wird nach Nutzerentscheidung über PDFium gelesen (optionales Extra `pdfium`), mit derselben Vorbereitung (`prepare_pdf`) und Qualitätsbewertung; Extraktorkennung `pdfium`. Fehlt `pypdfium2`: `PdfAesUnsupportedError` (`PDF_AES_UNSUPPORTED`). Der PDFium-Rückfall in `prepare_pdf` öffnet mit demselben Kennwort; ohne Kennwort unverändert.
- [x] **Handler `renault.kontoauszug` / `kontoauszug` (IMPLEMENTED, Modul `plugins/renault.py`):** Layout A („KONTOAUSZUG Nr.“, +/−) und Layout B („Bu-Tag Wert Vorgang“, H/S; Titel auch gesperrt). Konto über IBAN (Layout A zusätzlich Kontonummer), Produkt Tagesgeld/Festgeld, EUR. Je Buchungszeile eine tatsächliche Geldbewegung mit Buchungstag, Wertstellung, Vorgang, Gegenpartei (erste Folgezeile bei Überweisungen/Umbuchungen) und Verwendungszweck (übrige Folgezeilen). Jahr aus dem neuen Kontostand, Dezemberbuchung im Januarauszug korrekt. Zinsabschluss/„Zinsen/Kontoführung“/„Zins“ als Zinsgutschrift, „Storno Abschluss“ als Zinsbelastung, KapSt/Soli (auch „Steuererstattung Kap.Steuer/Sol.Zuschl“) als Steuerbelastung bzw. -erstattung mit Bemessungsgrundlage aus der Folgezeile. Detailzeilen (Habenzinszeilen, „>“-Vorschau, Rechnungsabschluss-Seite, Konditionsänderung) werden nicht gebucht.
- [x] **Prüfungen:** Saldo (`BALANCE_MISMATCH`), Layout A „GESAMTUMSATZ“ (`TOTAL_MISMATCH`) und „Summe Zinsen/Kontoführung“, Layout B Habenzinszeilen = Abschluss (`INTEREST_DETAIL_MISMATCH`) und Steuervorschau = Steuerbelastungen (`TAX_DETAIL_MISMATCH`); unbekannter Vorgang `UNKNOWN_BOOKING_TYPE` (ERROR, Betrag bleibt). Erstauszug „alter Kontostand“ ohne Datum: Anfangsdatum unbekannt. Zinswertstellung „30.02.“ (30/360, kein Kalendertag) bleibt unbekannt, Originalzeile als Fundstelle.
- [x] **Handler `zinsmitteilung` (IMPLEMENTED):** Festgeld-Zinsmitteilung als Information ohne Ereignis (Bewegung steht im Auszug): Kontoattribute Festgeldnummer, Zinssatz, Laufzeit, Zinszeitraum, Zinsen, einbehaltene KapSt/SolZ/KiSt, Saldo vorher; Kontostand nur „Kontosaldo neu“. Prüfung Saldo + Zinsen − Steuern = Saldo neu (`INTEREST_NOTICE_MISMATCH`).
- **Korpus (199 eindeutige PDFs, lesend):** alle lesbar; 162 Kontoauszüge und 7 Zinsmitteilungen erkannt, alle ohne Hinweis (526 Buchungen). Saldenkette je Konto (5 IBANs) lückenlos. **Befund:** 14 Auszüge liegen inhaltsgleich doppelt vor (andere Dateibytes, gleicher Zeitraum und gleiche Salden; 12 beim Gemeinschaftskonto) – Dublettenschutz beim Import beachten. Steuerbescheinigungen, Freistellungsauftrag und Anschreiben werden nicht erkannt.
- **Prüfung:** Renault-Tests 14, Extraktionstests 4 neu (leeres Benutzerkennwort RC4, echtes Kennwort ohne/falsch/richtig, AES-Pfad über PDFium simuliert, AES ohne PDFium); ein echtes AES-PDF ist synthetisch nicht erzeugbar (pypdf braucht dafür `cryptography`), der AES-Pfad ist am Korpus geprüft. Handlerzahl 66 (61 implementiert, 5 Metadaten); Parsersuite 587 bestanden; Ruff sauber.
- **Paket:** 0.36.0, API 0.17, Schema 1.23.0 (unverändert). Wheel SHA-256 `b689f1d0a3d692100e7f352821ec9e2942d1b3f011b3f7ee648752c74d53b7c3`.

## Parser 0.37.0 – ING-Depotübersicht im aktuellen Exportformat (3. Dezember 2026, Auftrag 4.67)

- [x] **CSV-Extraktion:** UTF-8 (optional mit BOM) hat Vorrang; ist die Datei kein gültiges UTF-8, wird sie als Windows-1252 gelesen. Bytes ohne Windows-1252-Zeichen bleiben `CsvExtractionError`. Die gelesene Kodierung steht in den Dokumentmetadaten (`source_encoding`).
- [x] **Handler `user.ing-wertpapiere` / `depotuebersicht`:** Neben dem älteren Export (Komma, Punkt als Dezimaltrenner) wird der aktuelle Webbanking-Export gelesen: Semikolon als Trenner, deutsche Zahlen mit Tausenderpunkt und Dezimalkomma, Gesamtwertzeile mit leerem Anführungszeichenfeld. Zahlen werden exakt in Punktschreibweise übertragen; Fundstelle bleibt die Originalzeile. Spaltenprüfung, Gesamtsummen-Abgleich und Vollständigkeit unverändert. Pluginversion unverändert (bisheriges Format liefert identische Ergebnisse).
- **Korpus (lesend):** aktueller Export eines Depots mit 22 Positionen `COMPLETE` ohne Hinweis.
- **Prüfung:** ING-CSV-Tests 22 (neu: Windows-1252 gelesen und undefiniertes Byte abgelehnt; Semikolon-Export vollständig mit deutschen Zahlen, Tausenderpunkt und Evidenz); Parsersuite 588 bestanden; Ruff sauber.
- **Paket:** 0.37.0, API 0.17, Schema 1.23.0 (unverändert). Wheel SHA-256 `13c91e8999299bc25e66aa02e3c8ce082f3ba8b814dbe85faf2d45127d4cad1a`.

## Parser 0.38.0 – Ex-post-Kostenausweis comdirect und ING (3. Dezember 2026, Auftrag 4.68)

- [x] **Vertrag `CostReport` (API 0.18, Schema 1.24.0):** `ParsedDocument.cost_reports` mit Berichtszeitraum, Bank, Depot- bzw. Kundennummer, durchschnittlichem Bestand, Gesamtzeilen und Positionen je Wertpapier (Name, WKN, ISIN, Wertpapierart). Kostenarten `CostCategory`: SERVICE, THIRD_PARTY_SERVICE, PRODUCT, FOREIGN_EXCHANGE, ACCOUNT_FEES, TOTAL sowie die „davon“-Angaben INDUCEMENT und REFUNDED. Beträge positiv und exakt; nicht ausgewiesene Kostenarten fehlen, nie 0. Reine Information ohne Geld- oder Stückbewegung. Jede Zeile mit Fundstelle; `validate_parsed_document` prüft die Evidenz.
- [x] **Handler `user.comdirect-ertraege` / `kostenreport_jahr`:** „Kosteninformation zum Wertpapiergeschäft – Jahresreport“ (vorher als ex-ante-ähnliches `kosteninformation_mifid_ii` mit nur dem ersten Treffer je Kostenart erkannt). Beide Layouts: Betrag in derselben oder der folgenden Zeile. Jahrgänge ohne WKN behalten nur den Banknamen; die WKN wird nicht ergänzt. Je Wertpapier und für die Übersicht gilt Dienstleistung + fremd + Produkt = Gesamtkosten, sonst Fehler. Unbekannte Kostenzeilen sind Fehler. Weicht die Summe der Einzelprodukte (plus Depotentgelte) von den Gesamtkosten ab, folgt die Warnung `COST_REPORT_POSITIONS_DIFFER` (Rundung des Belegs).
- [x] **Handler `user.ing-wertpapiere` / `kostenaufstellung`:** „Kostenaufstellung“ zum Direkt-Depot. Depotnummer, Berichtszeitraum, durchschnittlicher Depotbestand, aggregierte Übersicht und Wertpapierebene mit ISIN/WKN. Dienstleistung + Fremdwährung + Produkt = Gesamtkosten je Ebene, sonst Fehler; unbekannte Kostenzeilen sind Fehler.
- **Offen:** finvesto „Individuelle Kosteninformation (Ex-post)“ (anderer Aufbau mit Unterdepot und Fondsportfolio) als eigener Auftrag.
- **Korpus (lesend):** comdirect-Jahresreports 2018–2025 und ING-Kostenaufstellungen 2019–2025 vollständig gelesen; fünf comdirect-Jahrgänge mit Rundungswarnung von 0,01–0,02 EUR.
- **Prüfung:** neue Tests `tests/unit/test_cost_reports.py` (7, synthetisch); Parsersuite 595 bestanden; Ruff sauber.
- **Paket:** 0.38.0, API 0.18, Schema 1.24.0. Wheel SHA-256 `483dbb98b05791a62f7ebbe44fb48b000d229c57209038e8deec23ad5af15715`.

## Parser 0.38.1 – Baader-Mindermengenzuschlag ohne Zusatz „Finanzen.net“ (3. Dezember 2026, Auftrag 4.69)

- [x] **Handler `baader.pdf` / `wertpapierabrechnung`:** Die Gebührenzeile `Mindermengenzuschlag` wird mit und ohne den Zusatz `Finanzen.net` als Gebühr gelesen, bei Kauf und Verkauf. Betragsprüfung und Fundstelle bleiben unverändert. Andere unbekannte Gebührenzeilen bleiben ein Fehler; es gibt keine allgemeine Zuschlagserkennung und keine Ableitung aus der Differenz.
- **Korpus (lesend):** 189 eindeutige Baader-Wertpapierabrechnungen werden alle gelesen, 11 davon mit Zuschlag (10 in der alten Form, 1 in der neuen Form vom November 2026).
- **Prüfung:** Baader-Tests 26. Neu: Zuschlag in beiden Formen bei Kauf und Verkauf, unbekannte Gebührenzeile bleibt Fehler; die neue Form ohne Korrektur rot geprüft. Parsersuite 598 bestanden; Ruff sauber.
- **Paket:** 0.38.1, API 0.18, Schema 1.24.0 (unverändert). Wheel SHA-256 `bf3796f7de3f90c3d639b60ea88bdb28d466506488eb8c918695b205700184fd`.

## Parser 0.62.0 – FNZ-Steuerbescheinigung in Wort-für-Wort-Textlage (12. Dezember 2026, F3-Folge)

- Handler `fnz.finvesto` / `steuerbescheinigung`: Liefert die Zeilenlage („Zeile n Bezeichnung … Betrag“) nichts, wird die Wort-für-Wort-Textlage gelesen: „Zeile n [oder m]“, darunter Euro-Teil und „,Cent“ je auf eigener Zeile, danach die Bezeichnung bis zur nächsten „Zeile“. Übernommen wird eine Angabe nur, wenn die zusammengefasste Bezeichnung mit einer bekannten Bezeichnung beginnt und genau einmal vorkommt; Fundstelle wörtlich aus dem Beleg. Bleibt nichts, weiter nur der Hinweis `FNZ_STEUERBESCHEINIGUNG_TEXTLAGE`.
- **Korpus (lesend):** Bescheinigung 2025 liefert jetzt sechs Jahreswerte ohne Hinweis und Validierungsfehler; die Bescheinigung 2024 (Zeilenlage) unverändert. Auf einer Profilkopie übernommen: KapESt und Soli 2025 laut Bank gleich Portman.
- **Prüfung:** `tests/unit/test_fnz_finvesto.py` (Wortlage mit Werten, Fußnote ohne Betrag, negativer Betrag; doppelte Bezeichnung → nur Hinweis). Parsersuite bestanden (außer Versionsabgleich gegen das installierte Paket in fremder Umgebung).
- **Paket:** 0.62.0, Schema 1.29.0 (unverändert).

## Parser 0.61.0 – Baader: Vorgangs-Nr. der Dividendenabrechnung (12. Dezember 2026, Schema 1.29.0)

- Neues optionales Ereignisfeld `order_reference` (+ Fundstelle): zweite Vorgangskennung neben `bank_reference`, roh wie gedruckt. Ältere Nutzlasten werden mit „unbekannt“ ergänzt.
- Baader-Dividendenabrechnung liefert die „Vorgangs-Nr.“ (mindestens sechs Ziffern), wenn genau eine im Beleg steht; mehrere verschiedene oder keine → unbekannt. Der Periodenkontoauszug nennt dieselbe Nummer in der Buchungszeile, auch wenn dort die ISIN fehlt (Ersatzabrechnung nach Storno).
- **Korpus (Profilkopie):** 60 von 60 Baader-Dividendenbelegen mit Vorgangs-Nr., keine Validierungsfehler.
- **Paket:** 0.61.0, Schema 1.29.0.

## Parser 0.60.0 – comdirect: Steuerübersicht auch in Spalten- und Wechsellage (11. Dezember 2026, C1-Folge)

- Die Steuerübersicht wird jetzt Zeile für Zeile gelesen: „Bezeichnung Betrag“ wie bisher; Bezeichnungen ohne Betrag warten der Reihe nach auf die folgenden reinen Betragszeilen (Wechsellage 1:1, Spaltenlage n:n). Eine einzelne an der Bezeichnung klebende Fußnotenziffer wird übergangen. Jede Unstimmigkeit (Betrag ohne wartende Bezeichnung, übrig bleibende oder doppelte Bezeichnung, fremde Zeile, während Bezeichnungen warten) liefert keinen Stand – nie verschoben zugeordnet.
- **Korpus (Profilkopie, 239 Finanzreports):** 214 Stände statt 170 (212 mit Freibetrag); alle bisherigen Werte unverändert, zwei Reports gewinnen Werte hinzu; 1 Report mit Steuerübersicht bleibt ohne Stand. Keine neuen Validierungsfehler.
- **Paket:** 0.60.0, Schema 1.28.0 (unverändert).

## Parser 0.59.0 – comdirect: Steuerübersicht im Finanzreport (11. Dezember 2026, Prüfbefund C1)

- **C1:** Die „Steuerübersicht / Steuerliche Daten“ des Finanzreports wird als `LossOffsetStatement` (Quelle `TAX_NOTICE_STATE`, Stichtag = Reportstichtag) geliefert: Salden Aktien/Sonstige (`STOCK_BALANCE`/`OTHER_BALANCE`), Verlustverrechnungstöpfe (`STOCK_LOSSES`/`OTHER_LOSSES`), anrechenbare und angerechnete Quellensteuer, abgeführte KapESt/Soli/KiSt (`taxes`, Spalte „nachher“), Freibetrag eingereicht → verbleibend (`EXEMPTION_REMAINING` vor/nach) nur, wenn eingereicht − in Anspruch genommen = verbleibend (sonst Hinweis `COMDIRECT_STEUERUEBERSICHT_FREIBETRAG`). Depot nur, wenn der Report genau ein Depot nennt. Kumulierter Kundenstand, nie summiert.
- **Nur Zeilenlage:** Werte nur aus Zeilen „Bezeichnung Betrag“, jede Bezeichnung genau einmal. Reports, in denen Bezeichnungen und Beträge getrennt stehen (Spalten- oder Wechsellage), liefern keinen Stand.
- **Korpus (Profilkopie, 239 Finanzreports):** 170 mit Stand (168 mit Freibetrag), 45 mit Steuerübersicht in Spalten-/Wechsellage ohne Stand, 24 ohne Steuerübersicht. Keine neuen Validierungsfehler.
- **Paket:** 0.59.0, Schema 1.28.0 (unverändert).

## Parser 0.58.0 – Baader-Jahressteuerbescheinigung als Jahressummen (11. Dezember 2026, Schema 1.28.0)

- **Neuer Handler** `baader.pdf/steuerbescheinigung` (74 Handler). Textlage blockweise „Betrag / Bezeichnung / EUR / Zeile n Anlage KAP“; ein Block wird nur übernommen, wenn er genau einen Betrag und genau eine bekannte Bezeichnung enthält, sonst Hinweis `BAADER_STEUERBESCHEINIGUNG_ZEILE`. Werte: Kapitalerträge, davon Aktiengewinne, Sparer-Pauschbetrag, KapESt, Soli, KiSt, angerechnete Steuer (je soweit gedruckt).
- **Schema 1.28.0:** `AnnualTaxStatement.customer_number` (Kunden-/Stammnummer laut Beleg, sonst unbekannt). Die Bescheinigung gilt für alle Konten/Depots und nennt keine Depotnummer, nur die „Stamm-Nr.“; der Parser leitet keine Depotnummer ab. Ältere Nutzlasten (1.27.0) erhalten `customer_number` = unbekannt.
- **Korpus (Profilkopie):** 3 Bescheinigungen 2023–2025 mit Werten und Stamm-Nr.; dieselben Werte wie der Summennachweis der Erträgnisaufstellung (B6). Übrige Baader-Belege unverändert erkannt.
- **Paket:** 0.58.0.

## Parser 0.57.0 – Deka: eigenständige Jahressteuerbescheinigung (11. Dezember 2026, Prüfbefund D2)

- **D2:** Neuer Handler `user.deka-quartalsbericht/steuerbescheinigung` (Plugin 1.1, 73 Handler) für die Steuerbescheinigung, die ohne Depotübersicht als eigenes Anschreiben kommt. Auswertung wie D1 (Zeilen „Bezeichnung Betrag KAP: Zeile n“), Depot über „DekaBank Depot Nr.“; nur `annual_tax_statements`, kein Depotstand, keine Buchung. Ohne eindeutige Zeilen nur Hinweis `DEKA_STEUERBESCHEINIGUNG_TEXTLAGE`.
- **Abgrenzung:** Dokumente mit Berichtstitel und Depotübersicht bleiben `quartalsbericht` (dort liest D1 die eingebettete Bescheinigung).
- **Korpus (Profilkopie):** 3 Bescheinigungen 2022–2024 mit Werten, 35 Quartalsberichte unverändert, keine Validierungsfehler.
- **Paket:** 0.57.0, Schema 1.27.0 (unverändert).

## Parser 0.56.0 – FNZ-Jahressteuerbescheinigung als Jahressummen (11. Dezember 2026, Prüfbefund F3)

- **F3:** Neuer Handler `fnz.finvesto/steuerbescheinigung` (Plugin 2.5, 72 Handler). Die Bescheinigung („Steuerbescheinigung JJJJ … folgende Angaben bescheinigt“) wird zu `annual_tax_statements`: Höhe der Kapitalerträge, davon Gewinn aus Aktienveräußerungen, in Anspruch genommener Sparer-Pauschbetrag, Kapitalertragsteuer, Solidaritätszuschlag, Kirchensteuer (nur wenn gedruckt), angerechnete ausländische Steuer, jeweils mit Zeile der Anlage KAP. Depot über „Depot-/Konto-Nr“. Keine Buchung, kein Ereignis.
- **Nur eindeutige Zeilen:** Werte nur aus Zeilen „Zeile n [oder m] Bezeichnung … Betrag“, jede Bezeichnung genau einmal. In der Wort-für-Wort-Textlage wird nichts geliefert, nur der Hinweis `FNZ_STEUERBESCHEINIGUNG_TEXTLAGE`.
- **Zeitraum:** Kalenderjahr; stehen hinter „für den Zeitraum“ Daten, gilt dieser Teilzeitraum.
- **Nicht geliefert:** nicht ausgeglichene Verluste und noch nicht angerechnete ausländische Steuer (kein Schlüssel im Schema; Schemaerweiterung wäre ein eigener Auftrag).
- **Korpus (Profilkopie):** 5 FNZ-Bescheinigungen; 4 mit Werten (2021–2024, Depot zugeordnet, Soli = 5,5 % der KapESt), 1 (2025) in Wort-für-Wort-Lage ohne Werte. Keine Validierungsfehler.
- **Paket:** 0.56.0, Schema 1.27.0 (unverändert).

## Parser 0.55.0 – Deka: eingebettete Steuerbescheinigung als Jahressummen (11. Dezember 2026, Prüfbefund D1)

- **D1:** Jahresdepotauszug bzw. Q4-Bericht enthalten die Steuerbescheinigung („werden für das Kalenderjahr … folgende Angaben bescheinigt“). Daraus werden `annual_tax_statements` (Jahressummen laut Bank, wie Baader B6): Höhe der Kapitalerträge, in Anspruch genommener Sparer-Pauschbetrag, Kapitalertragsteuer, Solidaritätszuschlag, angerechnete ausländische Steuer, jeweils mit Zeile der Anlage KAP.
- **Nur eindeutige Zeilen:** Übernommen wird nur, wo Bezeichnung, Betrag und „KAP: Zeile n“ auf einer Zeile stehen und die Bezeichnung genau einmal vorkommt. In der Spalten-Textlage (Beträge getrennt von den Bezeichnungen) wird nichts geliefert, ebenso bei über mehrere Zeilen verteilter Kirchensteuer.
- **Depot:** Die Bescheinigung kann mehrere Depots desselben Kunden zusammenfassen; zugeordnet wird das Depot des Berichts.
- **Kapitalertragsteuer auf Vorabpauschalen:** steht in den Berichten nur als Erläuterungstext ohne Betrag, deshalb nichts geliefert.
- **Korpus (Profilkopie, 35 Berichte):** 5 Bescheinigungen (2016, 2018–2021) mit Werten, 2 in Spalten-Textlage ohne Werte, keine Fehler.
- **Paket:** 0.55.0, Schema 1.27.0 (unverändert).

## Parser 0.54.0 – FNZ-Freistellungsstand: Umsatzabrechnung und Erträgnisaufstellung (11. Dezember 2026, Prüfbefund F1/F2)

- **F1:** Die Umsatzabrechnung druckt „Ihr Freistellungsauftrag in Höhe von … ist vorgemerkt“ und „verbleibender Freistellungsbetrag …“. Daraus wird ein Bankstand in `loss_offsets` (`TAX_NOTICE_STATE`, `EXEMPTION_REMAINING`; „nach“ = verbleibend, „vor“ unbekannt). Stichtag ist das späteste Buchungsdatum. Den vorgemerkten Auftrag enthält das Attribut `exemption_order_amount`. Ohne beide Zeilen oder bei Buchungen in verschiedenen Jahren wird nichts geliefert. Der Parser leitet keinen Verbrauch je Umsatz ab.
- **F2:** Die Tabelle „Freistellungsgründe“ der Erträgnisaufstellung (Handler `vorabpauschale`) wird als Jahresstand zum Ende des Zeitraums geliefert: Verlusttöpfe Aktien/Sonstige, Sparerpauschbetrag und ausländische Quellensteuer, jeweils vor = Gesamt und nach = Verfügbar. Jede Zeile muss Gesamt − Inanspruchnahme = Verfügbar erfüllen, sonst gibt es den Hinweis `FNZ_FREISTELLUNG_TABELLE_WIDERSPRUCH`. Je Vorabpauschale wird das Buchungsdatum als Zuflussdatum übernommen.
- **Bewusst nicht geliefert:** „Inanspruchnahme Sparerpauschbetrag“ je Position. In V10 haben die Ausschüttungen derselben Aufstellung keine Steuermitteilung. Ein belegter Verbrauch nur der Vorabpauschalen ließ den Jahresverbrauch an der Profilkopie als vollständig erscheinen, obwohl er nur etwa 50–60 % des Bankwerts betrug.
- **Korpus (Profilkopie):** 47/47 Umsatzabrechnungen mit Bankstand, 2/2 Erträgnisaufstellungen mit Tabelle, keine Fehler.
- **Paket:** 0.54.0, Schema 1.27.0 (unverändert).

## Parser 0.53.0 – ING-Steuerangaben: Pauschbetragsstand, Verkauf, Teilfreistellung, ältere Vorabpauschale (11. Dezember 2026, Prüfbefund I1–I4)

- **I1:** Ertragsmitteilungen ohne Zeile „Mit Sparer-Pauschbetrag verrechnet“ (z. B. Gemeinschaftsdepot) liefern den Verbrauch als Stand „vor Ertrag“ − „nach Ertrag“, mit beiden Fundstellen. Gilt nur, wenn jeder Stand genau einmal gedruckt ist; sonst bleibt der Verbrauch unbekannt. Für Vorabpauschalen gilt dasselbe als Rückfall.
- **I2:** Verkaufsabrechnungen liefern den steuerpflichtigen Kapitalertrag, den verrechneten Sparer-Pauschbetrag und die angerechnete ausländische Quellensteuer, je mit Fundstelle. Ein Gewinn ohne Steuerzeile ergibt eine Steuerinformation (`INCOME_TAX_STATUS`); den Verbrauch enthält sie nur, wenn er gedruckt ist. Verluste erzeugen kein Steuerereignis. Die Stände „vor/nach Geschäft“ stehen in `loss_offsets` (Sparer-Pauschbetrag nur „nach“, „vor“ unbekannt).
- **I3:** Bei Fondsausschüttungen wird der Teilfreistellungssatz aus „abzgl. Teilfreistellungsbetrag xx %“ gelesen, nur bei genau einem gedruckten Satz.
- **I4:** Vorabpauschale im älteren Format „… InvStG EUR x“ (Währung vor dem Betrag); Korrekturen behalten das Minus, auch beim Satz je Stück.
- **Korpus (Profilkopie, 223 ING-Belege):**
  - 44 Dividenden: Verbrauch jetzt belegt 0. Dort ist der Stand vor und nach Ertrag 0,00, KapSt wird einbehalten.
  - 10 Ausschüttungen mit Teilfreistellungssatz.
  - 2 Verkäufe mit Steuerdetails, 1 neue Steuerinformation, 9 Verkäufe mit Topfstand.
  - 4 Vorabpauschalen mit Wert vor Teilfreistellung.
  - Keine neuen Fehler.
- **Paket:** 0.53.0, Schema 1.27.0 (unverändert).

## Parser 0.52.0 – Baader-Steuerbelege: Bemessungsgrundlagen, Vorabpauschalzeilen, Erträgnisaufstellung (11. Dezember 2026, Prüfbefund B1–B3, B6, B7)

- [x] **B1 Bemessungsgrundlagen brutto/netto:** Dividende, Vorabpauschale und Verkauf mit Steuerzeilen liefern „Steuerpflicht brutto“ als `assessment_basis` und „Steuerpflicht netto“ als `taxable_amount` (Vorzeichen wie belegt, Fundstellen je Feld). Erkannt werden „Bemessungsgrundlage zur Kapitalertragsteuer“ und „… zur KESt (…)“. Mehrere verschiedene Zeilen werden nicht summiert (beide bleiben `UNKNOWN`). Freistellung und Verlustverrechnung werden nie aus der Differenz berechnet.
- [x] **B2 KapESt 0 und Quellensteuer:** Gedruckte Steuerbeträge von 0,00 bleiben erhalten. Fehlt bei einer Dividende die KapESt-Kopfzeile, ergibt eine einzige Belastungs- und Rückgabezeile gleichen Betrags im Berechnungsteil KapESt 0 (volle Anrechnung) mit beiden Fundstellen. `creditable_foreign_tax` = Spalte „Erhöhung“ des Merkpostens „angerechnete QueSt.“. Korrektur zum Prüfbefund: Die Zeile „Quellensteuer-Anrechnung“ unter den Bemessungsgrundlagen ist die Minderung der Bemessungsgrundlage, nicht der Anrechnungsbetrag.
- [x] **B3 Vorabpauschale je Monatszeile:** Neues `TaxEvent.advance_rows` (`AdvanceTaxRow`: vor/nach Teilfreistellung, Fondsart, Monat, brutto, netto, Fundstelle), ohne Summe und ohne Satz im Parser. `fund_type` (Belegtext) nur bei einheitlicher Fondsart. Das Verhalten mit einer einzelnen Zeile „vor Teilfreistellung“ (4.48) bleibt.
- [x] **B6 Neuer Handler `baader.pdf` / `ertraegnisaufstellung`:** Der Summennachweis wird als `AnnualTaxStatement` mit `AnnualTaxValue` (Schlüssel `ANNUAL_TAX_KEYS`, Verluste negativ, Zeile der Anlage KAP) gelesen. Nur ein volles Kalenderjahr wird akzeptiert. Unbekannte Summenzeilen erzeugen die Warnung `BAADER_SUMMARY_UNKNOWN_LINE`. Die Depotnummer wird nur übernommen, wenn sie eindeutig ist. Ein Sparer-Pauschbetrag wird nur als gedruckte Zeile übernommen. Es entsteht keine Buchung.
- [x] **B7 Einlagenrückgewähr:** `TaxEvent.capital_repayment` = Leistung aus dem steuerlichen Einlagekonto (§ 27 KStG); `gross_income` bleibt der belegte Bruttobetrag.
- **API/Schema:** API 0.19 unverändert, nur Ergänzungen: `AdvanceTaxRow`, `AnnualTaxStatement`, `AnnualTaxValue`, `ANNUAL_TAX_KEYS`, `ParsedDocument.annual_tax_statements`. Schema 1.27.0; Ergebnisse mit 1.26.0 erhalten leere bzw. `UNKNOWN`-Standardwerte. Baader-Plugin 2.2; 71 Handler.
- **Korpus (lesend):**
  - Alle 9 Vorabpauschalen: Monatszeilen vor/nach mit Monat, Fondsart einheitlich, brutto = netto.
  - 60 Dividenden: 57 mit Grundlage (alle brutto = netto), 40 mit angerechneter Quellensteuer, 1 mit KapESt 0, 1 mit Einlagenrückgewähr.
  - 3 Verkäufe mit Steuer: Grundlage belegt.
  - 3 Erträgnisaufstellungen (2023–2025): ohne unbekannte Zeile und ohne Prüffehler.
- **Prüfung:** 17 neue Baader-Tests. Parsersuite 655 bestanden; Ruff sauber.
- **Paket:** 0.52.0.

## Parser 0.51.0 – ING-Depotübersicht (CSV): nachträglich gespeicherte Exporte (8. Dezember 2026, Auftrag 4.83)

- [x] **Handler `ing` / `depotuebersicht` (Plugin 2.1):** Weicht der Aufbau ab, ist aber die verbundene Kopfzeile die bekannte Exportkopfzeile, liest der Handler jede Datenzeile über ISIN und genau eine Einheit `Stück`; die 13 bekannten Spalten folgen ab der Einheit, danach nur leere Zellen. Der zerfallene Name wird nicht übernommen (unbekannt), Fundstelle bleibt die Originalzeile. Titel- und Gesamtwertzeile analog. Hinweis `ING_CSV_SPALTEN_REKONSTRUIERT` (WARNING). Nicht eindeutig lesbare Zeile: weiter `ING_CSV_LAYOUT_UNBEKANNT`, keine Werte.
- Reine Zahlenzeilen **nach** der einzigen Gesamtwertzeile werden übergangen, je Zeile `ING_CSV_ZUSATZZEILE_IGNORIERT` (INFO); vor oder zwischen Positionen oder mit Text bleiben sie `ING_CSV_ZEILE_UNERKANNT`.
- Fall 2 (abweichender Gesamtwert) unverändert.
- **Korpus (lesend, 135 ING-CSV-Exporte):** geändert nur zwei Dateien (Ende 2021 und Anfang 2024, jetzt vollständig). Ein weiterer Export Ende 2021, in dem Dezimalkommas zu Spaltentrennern wurden, bleibt abgelehnt (nicht eindeutig).
- **Prüfung:** neue Tests mit synthetischem Muster (rekonstruiert, vier Ablehnungen, Zahlenzeile übergangen, unerkannte Zeilen). Parsersuite 638 bestanden; Ruff sauber.
- **Paket:** 0.51.0, API 0.19, Schema 1.26.0 (unverändert). Wheel SHA-256 `e5c42b94889ec46ab43287c8449f74f893d4cfdbb12cef80b4c8218f7a955926`.

## Parser 0.50.0 – Baader-Dividende: Bruttobetrag EUR und Umrechnungskurs (8. Dezember 2026, Auftrag 4.82)

- [x] **Handler `baader.pdf` / `dividende` (Plugin 2.1):** `TaxEvent.gross_income` = gedruckter „Bruttobetrag EUR“ (Fundstelle in `evidence_ids` des Steuerereignisses und des Ereignisses). Mehrere abweichende EUR-Bruttobeträge oder nur ein Fremdwährungsbetrag: unbekannt, keine Umrechnung. „Umrechnungskurs: EUR/‹Währung› ‹Kurs›“ wird `ExchangeRate` (Basis EUR, Kursdatum unbekannt). Storno unverändert (ohne Brutto und Kurs).
- Steuerfreie Dividende mit Bruttobetrag erhält ein Steuerereignis ohne Komponenten; `actually_withheld_tax` bleibt dann unbekannt (keine behauptete Null).
- Kontrolle Bruttobetrag EUR − Steuern = Gutschrift (EUR): Abweichung ergibt `BAADER_GROSS_MISMATCH` (WARNING), der Bruttobetrag bleibt laut Beleg.
- **Korpus (lesend, 509 Baader-Belege):** geändert nur 57 Dividenden (Brutto bekannt; 42 mit Umrechnungskurs; eine steuerfreie Dividende erhält ihr Steuerereignis); 3 Stornos und alle anderen Belege unverändert; kein Kontrollhinweis, keine Fehler.
- **Prüfung:** 4 neue Tests mit synthetischem Muster (Brutto und Kurs, Kontrollabweichung, ohne Brutto in EUR, steuerfrei). Parsersuite 632 bestanden; Ruff sauber.
- **Paket:** 0.50.0, API 0.19, Schema 1.26.0 (unverändert). Wheel SHA-256 `0e29d065f87ab6207982a60709850b549b18476cdf11a5a30beca175ba13e388`.

## Parser 0.49.0 – FNZ: Anteilsverkauf wegen Vorabpauschale, Depotbuchungstag (8. Dezember 2026, Auftrag 4.81)

- [x] **Umsatzabrechnung `fnz.finvesto` 2.4:** „Verkauf wegen Vorabpauschale ‹Betrag› mit Kursdatum … aus Depotposition …“ wird als Verkauf (`SELL`) gelesen: Stückabgang mit negativer Anteilszahl, Handelstag = Kursdatum, Ereignisdatum = Buchungsdatum, Bruttobetrag, Zahlungsbetrag 0,00 ohne Geldbewegung.
- Steuern: Die Steuer auf den Verkauf („abzgl. Steuern“) bleibt `WITHHOLDING_TAX` mit Einzelbeträgen. Der aus dem Erlös einbehaltene Betrag („abzgl. Steuereinbehalt“) wird `ADVANCE_TAX` mit `TOTAL_WITHHOLDING`, als Erläuterung. Abgleich: Brutto − Verkaufssteuer − Einbehalt = Zahlungsbetrag (±0,01); fehlt der Einbehalt oder passt er nicht, wird der Beleg abgelehnt statt geschätzt.
- **Anlass:** Der Verkauf fehlte im Bestand. Die Bestände laut Quartalsdepotauszug lagen danach um die verkauften Anteile unter den Buchungen, und der FIFO-Einstand blieb unbekannt.
- **Korpus (lesend, 244 FNZ-Belege):** Nur ein Beleg (zwei Kopien) ändert sich; er liefert zusätzlich den Verkauf. Es gibt keinen weiteren Verkauf wegen Vorabpauschale.
- **Prüfung:** Drei neue Tests mit synthetischem Muster (Werte; fehlender oder abweichender Einbehalt; Depotbuchungstag mit Fundstelle, JSON und Altformat).
- [x] **API (Schema 1.26.0):** Neues Feld `SecurityMovement.depot_booking_date` mit `depot_booking_date_evidence_ids` (Pflicht, wenn gesetzt): Tag, an dem die Bank die Stücke im Depot verbucht hat, nur wenn der Beleg ihn ausdrücklich nennt. FNZ setzt es aus „Ref. Nr. …, Buchungsdatum …“ jedes Umsatzes; der Quartalsdepotauszug enthält nur bis zu seinem Stichtag verbuchte Umsätze (Kauf mit Kursdatum am Stichtag, Buchung danach, fehlt im Bestand). `SecurityTrade.booking_date` bleibt unverändert, weil comdirect es in anderer Bedeutung füllt. Alte Ergebnisse (bis 1.25.0) werden mit `UNKNOWN` ergänzt; die Fundstellenprüfung umfasst das Feld.
- **Paket:** 0.49.0, API 0.19, Schema 1.26.0. Parsersuite 628 bestanden; Ruff sauber. Wheel SHA-256 `7c23707620d3d61fe31fe58a60c182e0ae480875458063a55e3207c541372a85`.

## Parser 0.48.1 – Abhängigkeit `pypdf[fonts]` (8. Dezember 2026, Nutzerauftrag)

- [x] pypdf warnte bei eingebetteten CFF-Type1-Schriften (u. a. FNZ-Belege), dass `fontTools` fehlt, und las deren Zeichenzuordnung nur näherungsweise. Abhängigkeit `pypdf>=6,<7` → `pypdf[fonts]>=6,<7` (fonttools 4.69.1). Keine Codeänderung an Plugins.
- **Korpusvergleich (lesend, 5219 echte PDFs, ohne/mit fontTools):** Text nur bei 6 Dateien (3 Dokumente, je doppelt) geändert, alle ohne Parser (FNZ-Schreiben zu Vertrags-/Bedingungsänderungen); dort entfallen falsche Leerzeichen vor Umlauten und Sonderzeichen. Erkennung, Extraktions-/Parserfehler, Validierung und alle Parserergebnisse unverändert.
- **Paket:** 0.48.1, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `88780e2b95c864b18ca6f933a49fd651a9bf6d341860a2f11af9538a56091b57`.

## Parser 0.48.0 – FNZ: Umsätze im Quartalsdepotauszug und Anteilsverkauf zur Entgeltbelastung (8. Dezember 2026, Auftrag 4.80)

- [x] `fnz.finvesto`/`depotauszug` liefert zusätzlich die Umsätze vor dem ersten Bestandsabschnitt (gleiche Regeln und Ereignis-ID wie `umsatzabrechnung`). Ein unlesbarer Umsatz ergibt `FNZ_STATEMENT_TRANSACTION_UNREADABLE` (ERROR) ohne Umsätze; der Bestand bleibt.
- [x] Anteilsverkauf zur Entgeltbelastung = `SELL` mit Stückabgang, Bruttobetrag aus der Wertpapierzeile, Entgelt als `FeeEvent` (`custody`/`vl_contract_fee` bzw. `account_fee`, im Zahlungsbetrag enthalten), keine Geldbewegung bei Zahlungsbetrag 0,00; `FNZ_FEE_SALE_UNSUPPORTED` entfällt. Fondsliquidation = `SELL`, Zahlungsbetrag auch aus „Abwicklung über IBAN“, Steuertabelle ohne Devisenkurs in EUR. Negative Anteilszahl bei Abgängen wird als Betrag gelesen. Plugin-Version 2.2 → 2.3.
- **Korpus (lesend):** aus Quartalsdepotauszügen 10 Käufe und 1 Fondsliquidation, dazu 9 Entgeltverkäufe in 8 Umsatzabrechnungen; keine Fehler.
- **Prüfung:** `tests/unit/test_fnz_finvesto.py` (Entgeltverkauf, abweichende Entgeltsumme, einzeilig neben Käufen, Depotauszug mit Kauf, Liquidation mit IBAN und EUR-Steuern, unlesbarer Umsatz behält Bestand). Parsersuite 625 bestanden; Ruff sauber.
- **Paket:** 0.48.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `f5351885898c245b2afe8dbdca758f10d1ced53adda422cafca38f1a246151e1`.

## Parser 0.47.0 – FNZ-Umsatzabrechnung: Devisenkurs der Ausschüttung (7. Dezember 2026, Auftrag 4.79)

- [x] `fnz.finvesto`/`umsatzabrechnung`: Ein `DIVIDEND` mit Steuertabelle (KapSt | SolZ | KiSt | Devisenkurs | abzgl. Steuern) in Fremdwährung liefert genau einen `ExchangeRate` EUR → Tabellenwährung mit dem gedruckten Kurs, ohne Kursdatum, Fundstelle = Steuertabelle. Ohne Steuertabelle, bei EUR oder nicht positivem Kurs kein Kurs. Wiederanlage, Kauf und Verkauf unverändert. Plugin-Version 2.1 → 2.2.
- **Korpus (lesend, 89 eindeutige FNZ-Umsatzabrechnungen):** 3 von 20 Ausschüttungen eines Fonds tragen die Steuertabelle mit Devisenkurs; die übrigen (ohne Steuerabzug) drucken keinen Kurs.
- **Prüfung:** `tests/unit/test_fnz_finvesto.py` (Kurs, Richtung, Fundstelle, JSON; Ausschüttung ohne Tabelle ohne Kurs). Parsersuite 622 bestanden; Ruff sauber.
- **Paket:** 0.47.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `62771c9b32ae883ca3446d22b15ef7a29ce6f6bed4208989c8740ec45161af2c`.

## Parser 0.46.0 – comdirect-Finanzreport: Kurs in Fremdwährung (7. Dezember 2026, Auftrag 4.78)

- [x] `comdirect.finanzreport`/`finanzreport` liefert den Positionskurs mit der gedruckten Kurswährung auch bei Fremdwährung (bisher nur EUR). Keine Umrechnung; Kurswert, Kaufwert und G/V bleiben EUR. Plugin-Version 3.0 → 3.1.
- **Korpus (lesend, 725 Finanzreports):** geändert nur Kurs und Kurswährung von 1665 Positionen (USD 1494, CHF 108, JPY 63); sonst keine Abweichung, keine Fehler.
- **Prüfung:** USD-Test in `tests/unit/test_comdirect_finanzreport_v10.py` angepasst. Parsersuite 621 bestanden; Ruff sauber.
- **Paket:** 0.46.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `b43ad7eb69eba1636b2e7d62d2881549b9e3f21c03cdcabc93a20ce3d1ec5215`.

## Parser 0.45.0 – pbb direkt Kontoauszug: „dazugehörige IBAN“ und Folgezeilen (7. Dezember 2026, Auftrag 4.77)

- [x] **Kontokennung:** `user.pbb-direkt`/`kontoauszug` liest die IBAN auch aus „dazugehörige IBAN:“. So drucken es alle echten Auszüge; bisher war nur „dazugeh. IBAN:“ erkannt. Ohne IBAN konnte V10 keinen echten pbb-Auszug einem Konto zuordnen.
- [x] **Folgezeilen einer Buchung:** Sie reichen bis zur nächsten Buchung, zu „Neuer Saldo“, zum Seitenkopf oder zum Fußtext und gehören zur Fundstelle.
  - Die BIC-Zeile entfällt.
  - Die IBAN-Zeile bleibt nur in der Fundstelle; die Zeile danach ist die Gegenpartei.
  - Übrige Zeilen ergänzen den Verwendungszweck, etwa die Festgeldlaufzeit „… vom ‹Beginn› bis ‹Ende›“.
- **Folge:** Die Konto-ID des Parsers entsteht jetzt aus der IBAN statt aus der Kontonummer; die Ereignis-IDs dieser Auszüge ändern sich. Plugin-Version 1.0 → 1.1.
- **Korpus (lesend, 30 pbb-PDFs):** Geändert sind nur die 13 Kontoauszüge: alle jetzt mit IBAN, 2 Festgeldanlagen mit vollständigem Zweck, 1 Überweisung mit Gegenpartei. Beträge, Arten, Salden und Meldungen sind unverändert; die übrigen 17 Belege sind identisch.
- **Prüfung:** 2 neue synthetische Tests (`tests/unit/test_pbb.py`). Parsersuite 621 bestanden (`--basetemp=.pytest-tmp`); Ruff sauber.
- **Paket:** 0.45.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `99f138a55817ecd1dc40e24642669bfa72540d50a596fd7669a6a0109e323a5d`.

## Parser 0.44.0 – Chase Tagesgeld-Kontoauszug (7. Dezember 2026, Auftrag 4.76)

- [x] **Neuer Handler `chase.kontoauszug` / `kontoauszug`** (Modul `plugins/chase.py`, Gruppe „Chase“): erkennt „Kontoauszug – Chase …“ mit BIC `CHASDEF2` bzw. „J.P. Morgan SE“ und Start-/Endsaldo. Konto über die IBAN im Kopf (Bank „Chase“, Tagesgeld aus dem Titel, EUR); Anfangssaldo zum Vortag des Zeitraums (Stand vor den Buchungen des ersten Tages), Endsaldo zum letzten Tag. Je Buchungsblock (Datum + Beschreibung, Gegenkonto-IBAN, Verwendungszweck, Betragszeile mit laufendem Kontostand) eine tatsächliche Geldbewegung; „Von/An …“ = `TRANSFER` mit Gegenpartei, „Zins…“ = Zinsbuchung, Steuerzeilen = Steuerbuchung, sonst `CASH_BOOKING`. Valuta wird nicht gedruckt und bleibt unbekannt. Seitenkopf/-fuß, „Kontoeröffnung“, Start-/Endsaldo-Zeilen und der Zinsabschnitt sind keine Buchungen.
- **Prüfungen:** laufender Kontostand je Buchung (`CHASE_RUNNING_BALANCE_MISMATCH`), Saldenkette (`BALANCE_MISMATCH`), Gutschriften/Belastungen gegen die Übersicht (`CHASE_SUMMARY_MISMATCH`), nicht auswertbare Zeile (`CHASE_BOOKING_ROW_UNRECOGNIZED`) – jeweils Fehler, nichts geschätzt.
- **Korpus (lesend):** ein echter Auszug (2 Seiten): 6 Buchungen, Salden- und Übersichtsprüfung ohne Meldung.
- **Prüfung:** 7 neue synthetische Tests (`tests/unit/test_chase.py`); Registry-Zählung auf 70 Handler/12 Einstiegspunkte/10 Gruppen. Parsersuite 619 bestanden (`--basetemp=.pytest-tmp`); Ruff sauber.
- **Paket:** 0.44.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `d8cf1e9c568886e4d3394f2ae51eb500ea01eb1dec5b27bec8822fa7ab9bd8db`.

## Parser 0.43.0 – Kurswährung der Depotpositionen in Reports (6. Dezember 2026, Auftrag 4.75)

- [x] **`DepotPosition.price_currency`** wird geliefert, wenn der Beleg die Kurswährung zur Position druckt, mit der Fundstelle des Kurses:
  - comdirect Finanzreport: Währung der Positionszeile, nur bei EUR-Kurs (wie bisher der Kurs selbst); ohne Kurs bleibt sie unbekannt.
  - Baader Quartalsaufstellung und Jahresdepotauszug: Währung der Bestandszeile.
  - ING Jahresdepotauszug: Währung hinter dem Kurs (bisher nicht erfasst; der Kurswert bleibt die letzte Betragsspalte in EUR).
  - FNZ/finvesto Depotauszug: Währung der Bestandszeile, auch Fremdwährung.
  - Deka Quartalsbericht: Spaltenkopf „Preis je Anteil EUR“ (auch umbrochen) auf der Seite der Bestandszeile; ohne eindeutigen Kopf unbekannt.
- **Regel:** Die Kurswährung wird nie aus Kurswert- oder Depotwährung abgeleitet (Prozentnotierung von Anleihen).
- **Korpus (lesend):** 278 Reportbelege der sechs Handler vor und nach der Änderung verglichen. Geändert ist nur `price_currency` (2496 Positionen), bei Deka zusätzlich die neue Fundstelle (35 Belege). Keine weiteren Werte, keine Fehler. Die 2496 neuen Kurswährungen: EUR 2467, USD 27, GBP 2. Ohne Kurswährung bleiben 556 comdirect-, Baader-, Deka- und ING-Positionen ohne gedruckte Währung bzw. ohne Kurs.
- **Prüfung:** Bestehende Handlertests um die Kurswährung erweitert (comdirect, Baader, ING mit USD, FNZ mit USD), neuer Deka-Test mit ein- und mehrzeiligem Kopf; ohne Korrektur rot geprüft. Parsersuite 612 bestanden; Ruff sauber.
- **Paket:** 0.43.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `e5065a90ed55589734ebee4eae57855169c5d1faab0212b8eb1bbbdf4632cc3e`.

## Parser 0.42.0 – undatierter Alter Saldo im comdirect-Altreport (4. Dezember 2026, Auftrag 4.74)

- [x] **Finanzreport-Altlayout (bis September 2009):** „Alter Saldo ‹Betrag›“ ohne Datum liefert das Saldodatum als unbekannt statt des Reportstichtags. Ein gedrucktes Saldodatum gilt; der Neue Saldo bleibt per Reportstichtag.
- **Anlass:** Mit dem Stichtag lag der Alte Saldo hinter den Buchungen seines Abschnitts. V10 setzte den Eröffnungsbestand des frühesten Reports danach und verlor dessen Buchungen.
- **Korpus (lesend):** Alle 239 vorhandenen Finanzreports vor und nach der Änderung verglichen: Nur die 33 Altreports ohne Saldodatum ändern sich, und nur im Datum des Alten Saldos.
- **Prüfung:** Zwei neue Tests (undatiert unbekannt, gedrucktes Datum bleibt). Parsersuite 611 bestanden; Ruff sauber.
- **Paket:** 0.42.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `a9c1cec01ae4ba8b547c5e2c5fb8ff140eef4fc820023c80e83af7520bef1225`.

## Parser 0.41.0 – comdirect-Finanzreport im Zellenlayout (4. Dezember 2026, Auftrag 4.72)

- [x] **Finanzreport ab Dezember 2026:** Der neue PDF-Erzeuger der Bank setzt jede Tabellenzelle in eine eigene Textzeile. Erkannt am Kopf „Ihre aktuellen Salden“ und „Saldo in EUR“ als eigene Zeilen; nur dann greifen die neuen Regeln, ältere Layouts bleiben unverändert.
  - Kontoübersicht: Kontoname, IBAN (optional BIC) und Saldo untereinander.
  - „Alter/Neuer Saldo“ mit Datum und Betrag in eigenen Zeilen; Gesamtsaldo ebenso.
  - Buchung: Buchungstag, Betrag, Valuta untereinander, danach Vorgang, Referenz und Text. Eine neue Buchung beginnt nur an Datum–Betrag–Datum; reine Datumszeilen im Text bleiben Buchungstext.
  - Depotposition: Stück, Kurs, Währung, Kurswert, Kaufwert, Gewinn/Verlust je eigene Zeile, danach Bezeichnung und Stückzinsen in wechselnder Reihenfolge.
  - Stichtag: Die Seitenfüße tragen das Druckdatum (Folgetag). Stichtag ist das Deckblattdatum, nur wenn der Gesamtsaldo dasselbe Datum belegt; sonst bleibt er unbekannt.
- **Korpus (lesend):** Alle 239 vorhandenen Finanzreports vor und nach der Änderung verglichen: nur der neue Report ändert sich. Er liefert jetzt drei Konten mit abgestimmten Salden, alle Buchungen mit Valuta und Referenz sowie einen vollständigen Depotbestand, ohne Meldungen.
- **Prüfung:** Drei neue Tests mit synthetischem Zellenlayout (Konten, Buchungen, Salden, Datumszeile im Text, Depotwerte und Fundstellen, Stichtag gegen Druckdatum); sie schlagen mit 0.40.0 fehl. Parsersuite 609 bestanden; Ruff sauber.
- **Paket:** 0.41.0, API 0.19 und Schema 1.25.0 unverändert. Wheel SHA-256 `d3e64b24c55fc7bc77dea6ffe072a088e52640cdde34d70e6c92923c2a501a5b`.

## Parser 0.40.0 – Krypto-Kauf im Baader-Kontoauszug mit Stück und Kurs (4. Dezember 2026, Auftrag 4.71)

- [x] **Perioden-/Tageskontoauszug Baader:** Zur Zeile „Krypto Kauf KRY … ‹Name› STK … Kurs ‹Währung› …“ trägt die Buchung (weiter `CASH_BOOKING`, Geld `ACTUAL`, Buchungsart unverändert) zusätzlich eine gedruckte Kaufangabe `SecurityTrade` (Seite `BUY`, Name, Stück, Kurs, Kurswährung, Belastung, Konto, Buchungstag; Fundstelle = Buchungszeile). Nur wenn Kurswährung = Kontowährung und Stück × Kurs = Belastung (±0,01); sonst bleibt es eine reine Geldbuchung. Der Auszug nennt kein Kürzel, nur den Namen.
- **Anlass:** Ein Teil der Kryptoabrechnungen ist reines Bild-PDF; Stück und Kurs stehen aber im Buchungstext des Auszugs.
- **Prüfung:** Zwei neue Baader-Tests (Werte; kein Kurs, abweichender Kurs, andere Kurswährung). Parsersuite 606 bestanden; Ruff sauber.
- **Paket:** 0.40.0, API 0.19 und Schema 1.25.0 unverändert (vorhandene Felder). Wheel SHA-256 `4809efa6e6c4a43c9e210cb810f8b0af33c356fc30bb7f235d99816e81fe71df`.

## Parser 0.39.0 – Baader-Kryptoabrechnung Kauf (4. Dezember 2026, Auftrag 4.70)

- [x] **Neuer Handler `baader.pdf` / `kryptoabrechnung`:** Liest die Baader-„Abrechnung über den Kauf von Kryptowerten“ (Vorgangs-Nr. `KRY …`) als Kauf: Stückzahl, Kurs, Kurswert, belastetes Baader-Konto (Geld `EXPECTED`, Valuta), Ausführungszeit und Kennung des Kryptowerts. Kurswert = Stück × Kurs (±0,01) und Ausführungszeile = Nominale werden geprüft. Verkauf, Storno und Abrechnungen mit Provision, Entgelt, Zuschlag, Steuer oder Spread werden abgelehnt statt geschätzt. Keine Depotangabe; das Zielkonto bestimmt V10.
- [x] **API:** Neues Feld `FinancialEvent.security_ticker` (Kürzel, `[A-Z0-9]{2,12}`, nur mit Fundstelle in `security_identity_evidence_ids`). Alte Ergebnisse (Schema 1.24.0) werden mit `UNKNOWN` ergänzt.
- **Korpus (lesend):** 30 Baader-Kryptoabrechnungen. 20 mit Textebene werden alle gelesen (20 eindeutige Vorgänge, Kennung durchgehend dieselbe). 10 Belege von März bis Dezember 2025 sind reine Bild-PDFs ohne Schriften; sie bleiben „nicht erkannt“ (OCR ist nicht Teil des Parsers).
- **Prüfung:** Neue Baader-Tests mit synthetischem Muster (Werte, Ablehnungsfälle, Storno, Kennungsprüfung, JSON-Feld). Parsersuite 604 bestanden; Ruff sauber.
- **Paket:** 0.39.0, API 0.19, Schema 1.25.0. Handler gesamt 69. Wheel SHA-256 `3c9d7b76543c6c911499f9ea890f802cedd89c992348c90dba9e2abfee9274f3`.
