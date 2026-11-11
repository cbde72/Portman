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
