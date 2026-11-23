# Parserauftrag – Bearbeitungsstand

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
- [~] **V10-Integration:** Lokaler V10-Parserpin 0.8.10 und End-to-End-Import
  der vier Reportwerte samt Währungen/Fundstellen sind geprüft. Portable
  Veröffentlichung/Pin und Webanzeige bleiben getrennte V10-Arbeiten.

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
  comdirect-Korrekturen/Stornos ohne belegte Buchung. Kein Handler gibt bisher `UNKNOWN` oder Status-/Datumsevidenz
  je Geldbewegung aus; die Befüllung ist je Handler ein eigener Schritt (ING 5.1, FNZ V10-136, Deka V10-137).
- [ ] **4.24 Baader-Depotübertrag – nur Befund:** Der Handler `depotuebertrag` liefert `TRANSFER_IN`/`TRANSFER_OUT`
  mit Instrument (ISIN/WKN mit Fundstelle), Stückzahl, Valuta und stabiler Referenz (`EINLIEFERUNG-`/`AUSLIEFERUNG-`).
  Lücken: Die Richtung stammt aus dem Text „Depoteinlieferung“ ohne eigene Fundstelle; Quell- und Zieldepot sind im
  Vertrag nicht getrennt abbildbar (nur `depot_id` des eigenen Depots). Erweiterung erst nach der V10-Entscheidung
  in V10-143 (einseitiger Eingang erlaubt oder Paar Pflicht).
- [x] **4.25 Snapshot-Vollständigkeit – Vertrag:** `DepotSnapshot.completeness` (`SnapshotCompleteness`
  `COMPLETE`/`INCOMPLETE`, sonst unbekannt) mit Pflichtfundstelle. Stichtag, Depotkennung, Positionen mit Kennung,
  exakter Stückzahl und optionaler Bewertung trugen bereits Einzelfeldbelege. Alle Handler lassen die
  Vollständigkeit vorerst unbekannt; die Befüllung (z. B. belegte Gesamtsumme über alle Positionen) ist je Layout
  ein eigener Schritt.
- [~] **4.26 Steuerinformation:** `TaxComponent.evidence_ids` ergänzt und im Baader-Handler je Steuerart gesetzt.
  `TaxEvent` trägt Steuerjahr/Zuflusstag mit Evidenzfeldern, Instrument (ISIN) und Depot bereits. Offen im
  Baader-Handler: Steuerjahr wird aus dem Valutajahr abgeleitet und ohne eigene Fundstelle ausgegeben,
  `accrual_date` fehlt, Buchungstag = Valuta trotz `EXPECTED`; ein Storno einer Vorabpauschale wird mangels
  geprüftem Originalbezug abgewiesen (kein Teilresultat). Korrektur erst nach Sichtung realer Layouts.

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
