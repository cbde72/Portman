# Vorabpauschale – Rückrechnung und Prognose (Konzept)

Stand 21. November 2026. Entscheidungen E1–E4 getroffen; Aufgaben V10-216 bis V10-223 in [TASKS.md](TASKS.md) (Abschnitt „Vorabpauschale“), Parseraufträge 4.48/4.49 in [Parserauftrag.md](Parserauftrag.md).

**Ziel:** Für jedes thesaurierende oder teilausschüttende Fondsinvestment je Depot vorhersagen, welche Vorabpauschale im Januar des Folgejahres zufließt, wie viel davon nach Teilfreistellung steuerpflichtig ist und ob der Freistellungsauftrag der Bank reicht. Beispiel: Prognose für das Kalenderjahr 2026, Zufluss am ersten Werktag 2027.

## Rechenregel (§ 18 InvStG, § 20 InvStG)

Je Fonds und Depot, gerechnet je Stück und mit dem Bestand multipliziert:

1. **Basisertrag** = Rücknahmepreis am Jahresanfang × Basiszins des Jahres × 0,7. Ist der Basiszins 0 oder negativ, entsteht keine Vorabpauschale.
2. **Deckel:** Der Basisertrag ist höchstens so hoch wie der Mehrbetrag = Rücknahmepreis am Jahresende − Rücknahmepreis am Jahresanfang + Ausschüttungen im Jahr. Bei Wertverlust gibt es keine Vorabpauschale.
3. **Vorabpauschale** = gedeckelter Basisertrag − Ausschüttungen im Jahr, mindestens 0.
4. **Erwerb im Laufe des Jahres:** Für jeden vollen Monat vor dem Erwerbsmonat mindert sich die Vorabpauschale um ein Zwölftel.
5. **Bestand:** Maßgeblich sind die Stücke am Jahresende. Was im Jahr verkauft wurde, löst keine Vorabpauschale aus.
6. **Zufluss** am ersten Werktag des Folgejahres (Beispiel aus dem Beleg: 2. Januar 2026 für das Jahr 2025).
7. **Teilfreistellung** nach Fondsart: Aktienfonds 30 %, Mischfonds 15 %, Immobilienfonds 60 % bzw. 80 % (Auslandsimmobilien), sonst 0 %. Steuerpflichtig = Vorabpauschale × (1 − Quote).
8. **Freistellungsauftrag:** Der steuerpflichtige Betrag wird bis zum Rest des Freistellungsauftrags dieser Bank verrechnet; darüber wird Kapitalertragsteuer samt Solidaritätszuschlag und gegebenenfalls Kirchensteuer vom Verrechnungskonto belastet.
9. **Späterer Verkauf:** Gezahlte Vorabpauschalen mindern den späteren Veräußerungsgewinn. Das ist kein Teil dieser Prognose, gehört aber später zu V10-125 (Kosten und Gewinn je Instrument).

**Kontrolle am Beleg vom 2. Januar 2026 (ING, INVESCO S&P 500 ACC, Jahr 2025):** ‹Betrag› × 30 % = ‹Betrag› Teilfreistellung; ‹Betrag› − 42,05 = ‹Betrag› steuerpflichtig; vollständig mit dem Sparer-Pauschbetrag verrechnet (‹Betrag› → ‹Betrag›).

Exakte Dezimal- bzw. Bruchwerte (`RationalAmount`); gerundet wird erst in der Anzeige. Wie die Banken je Stück runden, zeigt erst die Rückrechnung (Stufe 1); Abweichungen im Centbereich werden angezeigt, nicht wegkorrigiert.

## Eingangsdaten und ihre Herkunft in V10

| Größe | Quelle in V10 | Zustand heute |
|---|---|---|
| Stücke am Jahresende und Erwerbsmonat | Bestandsindex (`get_overview`) und Tranchen mit Anschaffungsdatum (FIFO, V10-209/214) | vorhanden; Stücke ohne Tranche haben keinen Erwerbsmonat → Zwölftelung unbekannt |
| Rücknahmepreis am Jahresanfang | Bewertungskurs nach Performance.md D5: letzter Kurs am/vor dem 31.12. des Vorjahres aus Finanzreport/Depotübersicht, Kauf/Verkauf oder `save_market_price` | Bewertungskurs nach D5 rechnet die Performance-Brücke bereits (`performance_bridge.py`, Reportkurs bzw. Kurswert ÷ Stück); `market_prices` ist im Profil leer. Wiederverwenden statt neu bauen |
| Rücknahmepreis am Jahresende | wie oben, für das laufende Jahr erst nach Jahresende belegt | für die Prognose unbekannt → siehe Entscheidung E2 |
| Basiszins | Tabelle je Jahr (BMF-Schreiben, Januar des Jahres), lokal gepflegt, kein Onlinedienst (TASKS.md, Abschnitt V10-42ff.) | fehlt |
| Ausschüttungen im Jahr | Ertragsvorgänge je Instrument und Depot | vorhanden; für das laufende Jahr nur bis heute |
| Teilfreistellungsquote | `save_fund_characteristic`/`get_fund_characteristic` (Fondsart, Quote, Gültigkeit, Quellbeleg) | Vertrag vorhanden, im Profil leer |
| Freistellungsauftrag und Verbrauch | V10-23/24: Aufträge je Steuerjahr und Bank-/Inhaberbezug, Verbrauch aus Belegen; Quellenstand „Sparer-Pauschbetrag nach Ertrag“ | Aufträge und Verbrauch vorhanden; Quellenstand vor/nach liefert der ING-Parser noch nicht |
| Kirchensteuerpflicht | `TaxSubject.no_church_tax` (Migration 0053) | vorhanden |
| Belegte Vorabpauschalen früherer Jahre | `instrument_tax_notices` (ADVANCE_TAX) | comdirect vollständig (17); ING nur steuerpflichtiger Betrag (21), Grundlage und Teilfreistellung fehlen → Parserauftrag |

Fehlend bleibt unbekannt: Fehlt eine Eingangsgröße, ist das Ergebnis dieser Zeile „unbekannt“ mit Grund, nie 0.

## Banken

Die Rechenregel gilt unabhängig von der Bank. Je Bank unterscheiden sich nur die Belege für die Rückrechnung (Stufe 1) und der Freistellungsauftrag. Für die Prognose (Stufe 2) genügen Bestand, Kaufmonate, Jahresanfangskurs und Ausschüttungen; die liefern Abrechnungen und Depotstände aller Banken.

| Bank | Parser (portman-parsers 0.26.0) | In V10 (Profil `web-test-neu-2026-11-12`) | Rückrechnung möglich |
|---|---|---|---|
| comdirect | `vorabpauschale`: Vorabpauschale vor Teilfreistellung, Bemessungsgrundlage, Teilfreistellungssatz, steuerpflichtig, Freistellungsverbrauch | 17 Belege mit Aufschlüsselung; den Teilfreistellungssatz reicht der V10-Adapter noch nicht weiter (`partial_exemption_rate` fehlt in der Feldliste von `parser_adapter.py`) | ja, nach kleiner Adapterergänzung |
| ING | `vorabpauschale`: nur steuerpflichtig und Freistellungsverbrauch | 21 Belege ohne Grundlage und Teilfreistellung | erst nach Parserauftrag |
| Baader, auch finanzen.net zero (Depotbank Baader) | `vorabpauschale`: Steuerbeträge je Art, Bemessungsgrundlage zur Kapitalertragsteuer, Zahltag als Zufluss; keine Vorabpauschale vor Teilfreistellung, kein Satz; „Steuertöpfe vorher/nachher“ nicht übernommen (Parserauftrag 4.26) | 0 – Übernahme ist V10-142 (offen); Korpus V10-134: 9 Vorabpauschalen | erst nach V10-142, vollständig erst nach Parserauftrag |
| FNZ | kein Handler für Vorabpauschalen (nur Kontoauszug, Umsatzabrechnung, Depotauszug) | 0 | nein; Belegtyp geklärt (siehe unten) |
| Deka | kein eigener Handler geprüft | 0 | offen |

**FNZ-Befund (21. November 2026, Textsuche in 151 eindeutigen FNZ-PDFs der Postkorbarchive, nur lesend):** FNZ stellt **keine eigene Vorabpauschalen-Mitteilung** aus. Belegt ist die Vorabpauschale nur an zwei Stellen:
- **Jährliche „Steuerbescheinigung / Steuerliche Information“** (jeweils im April): Jahreswert „Vorabpauschale“ je Depotposition, 4 Bescheinigungen 2022–2026 mit 0,00 / 0,00 / 6,97 / ‹Betrag›. Ob der Wert vor oder nach Teilfreistellung steht, ist am Beleg zu prüfen (der Erläuterungstext nennt die Bemessungsgrundlage „nach Abzug des … Teilfreistellungssatzes“). Kein Parserhandler; Teil der 84 nicht erkannten Inhalte aus V10-136.
- **Online-Auszug** (Februar 2026): „Verkauf wegen Vorabpauschale“ – FNZ verkauft Fondsanteile, um die Steuer zu bezahlen, und belastet die Steuer aus der Depotposition. Das ist eine **Stückbewegung** (Bestandsabgang), die der Bestand für die Prognose kennen muss; Online-Auszüge haben ebenfalls keinen Handler.

Folge: Rückrechnung bei FNZ nur jahresweise gegen die Steuerbescheinigung; Parserauftrag für Steuerbescheinigung und „Verkauf wegen Vorabpauschale“ im Online-Auszug.

## Stufen

**Stufe 1 – Rückrechnung belegter Jahre (Prüfstein).** Für jedes Jahr mit Vorabpauschalen-Beleg rechnet V10 aus den eigenen Daten nach und stellt das Ergebnis dem Beleg gegenüber: Basisertrag, Deckel, Zwölftelung, Teilfreistellung, steuerpflichtig, Verrechnung. Jede Abweichung wird je Fonds und Depot mit Ursache gezeigt (fehlender Kurs, Tranche ohne Datum, Quote fehlt, Rundung). Erst wenn die Rückrechnung die Belege trifft, ist die Prognose belastbar. Hierfür muss der ING-Parser die Aufschlüsselung liefern; comdirect reicht schon.

**Stufe 2 – Prognose des laufenden Jahres.** Gleiche Rechnung mit dem heutigen Bestand und den bekannten Kaufmonaten; Ergebnisse als „berechnet“ gekennzeichnet:
- **Obergrenze:** Basisertrag ohne Deckel und ohne künftige Ausschüttungen. Sie steht fest, sobald Basiszins und Jahresanfangskurs bekannt sind, und ist die Vorsichtsgröße für den Freistellungsauftrag.
- **Schätzung:** mit Deckel aus dem letzten bekannten Kurs (Kursdatum sichtbar) bzw. nach Entscheidung E2.
- Summe je Bank gegen den Rest des Freistellungsauftrags; erwartete Steuer und erwartete Belastung des Verrechnungskontos im Januar (Deckung prüfen).

**Stufe 3 – Anzeige in der Weboberfläche.** Eigener Abschnitt auf der Steuerseite: Tabelle je Bank → Depot → Fonds mit Stücken, Jahresanfangskurs, Basisertrag, Deckel, Ausschüttungen, Zwölftelung, Vorabpauschale, Teilfreistellung, steuerpflichtig, Status (belegt/berechnet/unbekannt); belegte Jahre mit Vergleich zum Beleg. Kein Diagramm.

## Entscheidungen (Nutzerentscheidung 21. November 2026)

- **E1 Basiszins:** lokale Tabelle in V10, vom Nutzer einmal im Jahr nach dem BMF-Schreiben ergänzt. Fehlt der Wert eines Jahres, bleibt die Vorabpauschale unbekannt. Nicht gewählt: fest im Programm je Version.
- **E2 Jahresendkurs im laufenden Jahr:** Obergrenze plus Schätzung mit dem letzten belegten Kurs (Finanzreport, Depotauszug, Kauf/Verkauf; Kursdatum sichtbar, „berechnet“), ohne externe Kursquelle. Nicht gewählt: nur Obergrenze; externe Kursquelle (bleibt V10-44).
- **E3 Teilfreistellungsquote:** aus den Belegen als Vorschlag ableiten (ausgewiesener Satz, sonst Teilfreistellungsbetrag ÷ Vorabpauschale vor Teilfreistellung) und vom Nutzer bestätigen lassen; erst bestätigt fließt sie in die Rechnung. Widersprechende Belege bleiben Prüffall. Nicht gewählt: nur manuell.
- **E4 Steuerbetrag:** zusätzlich zur Bemessungsgrundlage und zum Freistellungsrest die erwartete Steuer (Kapitalertragsteuer, Solidaritätszuschlag, Kirchensteuer nach Steuerbezug; mit Kirchensteuer nach § 32d Abs. 1 EStG ermäßigte KapSt) und die erwartete Januarbelastung je Verrechnungskonto bzw. bei FNZ der erwartete Anteilsverkauf. Anrechenbare ausländische Quellensteuer im Topf mindert die erwartete KapSt nur, soweit sie belegt ist.

## Voraussetzungen und Abgrenzung

- **Parserauftrag (portman-parsers, eigener Auftrag):** ING- und Baader-Handler `vorabpauschale` liefern `advance_before_partial_exemption`, Teilfreistellungsbetrag und `partial_exemption_rate` sowie den Freistellungsstand vor und nach Ertrag als Quellenstand, soweit im Beleg ausgewiesen; FNZ: Jahreswert aus der Steuerbescheinigung und „Verkauf wegen Vorabpauschale“ (Stückabgang) aus dem Online-Auszug.
- **V10:** Adapter übernimmt `partial_exemption_rate`; V10-142 Baader-Vorabpauschale als Steuerinformation speichern.
- **Bewertungskurs:** dieselbe Kursermittlung wie die Performance-Brücke (Performance.md D5) verwenden; keine zweite Kurslogik.
- Nicht Teil: Steuerberechnung für die Einkommensteuererklärung, Günstigerprüfung, Verlustverrechnungstöpfe über die belegten Werte hinaus, ausländische Fonds ohne deutschen Steuerabzug.
