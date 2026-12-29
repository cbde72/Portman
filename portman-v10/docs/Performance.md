# Portman V10 – Performance-Berechnung (Vorlage Portfolio Performance)

Stand: 19. November 2026. Analysiert: `github.com/portfolio-performance/portfolio`, Commit `024294d` (18.11.2026), nur gelesen. Ausgangsstand V10: Commit `84d1889`. Aufgaben: `TASKS.md`, Abschnitt „Performance nach Vorlage Portfolio Performance (V10-185 bis V10-207)“.

Diese Datei beschreibt, **was** PP rechnet und anzeigt und welche Regeln für V10 gelten bzw. noch offen sind. Sie ist Planung; Umsetzung nur auf ausdrücklichen Auftrag (AGENTS.md: keine Kurse/Renditebibliotheken ohne Auftrag).

## 1. Rechenkern in PP (`name.abuchen.portfolio.snapshot`, `…math`)

| Baustein | PP-Datei | Rechnung |
|---|---|---|
| Tagesreihe | `ClientIndex.calculate` | Für **jeden Kalendertag**: Bewertung `V[t]` = Geldkonten + Stück × letzter Kurs, auf Basiswährung umgerechnet. Zufluss `in[t]` = Einlage + Einlieferung von Wertpapieren; Abfluss `out[t]` = Entnahme + Auslieferung. Zusätzlich Tagesreihen für Steuern, Dividenden, Zinsen, Zinsbelastung, Gebühren, Käufe, Verkäufe. |
| TTWROR (zeitgewichtet) | `ClientIndex` | `delta[t] = (V[t] + out[t]) / (V[t−1] + in[t]) − 1` – Zufluss zählt zum Tagesanfang, Abfluss zum Tagesende. `kum[t] = (1 + kum[t−1]) · (1 + delta[t]) − 1`. Nenner 0 → `delta = 0`; Warnung, wenn trotzdem eine Wertänderung auftritt. |
| TTWROR p.a. | `PerformanceIndex` | `(1 + kum)^(365 / Tage) − 1` |
| Teilperiode | `PerformanceIndex.getPerformance(interval)` | geometrische Verknüpfung der Tagesdeltas; Basis der Monats-/Jahres-Heatmap und der Periodenbalken (`Aggregation`: Woche/Monat/Quartal/Jahr). |
| IZF (geldgewichtet) | `ClientPerformanceSnapshot`, `ClientIRRYield`, `math.IRR` | Zahlungsreihe: −Anfangsbestand, ± externe Flüsse, +Endbestand; Nullstelle des Kapitalwerts (Bisektion für Startwert, dann Newton). |
| Berechnungsbrücke | `ClientPerformanceSnapshot` | Anfangswert + Kursgewinne (unrealisiert) + realisierte Gewinne + Erträge − Gebühren − Steuern + Währungsgewinne + Ein-/Auslagen = Endwert; je Kategorie Positionen je Wertpapier/Konto. Realisiert/unrealisiert wahlweise FIFO oder gleitender Durchschnitt. |
| Abgeleitete Kennzahlen | `ClientPerformanceSnapshot` | Absolute Veränderung; Steuerquote = Steuern ÷ (Kursgewinne + realisiert + Erträge − Gebühren); Gebührenquote = Gebühren ÷ (Kursgewinne + realisiert + Erträge). |
| Investiertes Kapital, Delta | `PerformanceIndex.calculate[Absolute]InvestedCapital` | Startwert (Bewertung am Start bzw. Summe aller Einlagen bis Start) + kumulierte Nettozuflüsse; Delta = Bewertung − investiertes Kapital. |
| Risiko | `math.Risk` | Max. Drawdown auf der kumulierten TTWROR-Kurve (Peak → Tal, Dauer, längste Erholung, aktueller Drawdown). Volatilität = Std.-Abw. der täglichen Log-Renditen, nur Handelstage mit Bestand; annualisiert × √252; Semivolatilität nur Abweichungen unter dem Mittel. Sharpe = (IZF − risikofreier Zins) ÷ annualisierte Volatilität. |
| Wertpapierebene | `snapshot/security/*`, `LazySecurityPerformanceRecord` | Je Wertpapier: IZF (Kauf/Verkauf/Ein-/Auslieferung, Dividende **brutto** = Betrag + Steuer, Steuerbuchungen ignoriert), TTWROR (Filter auf das Wertpapier), Einstand FIFO/gleitender Durchschnitt, Kursgewinn absolut/%, Dividendensumme, -anzahl, letzte Zahlung, Rhythmus, Gebühren, Steuern, Drawdown, Volatilität. |
| Benchmark | `SecurityIndex` | Kursreihe eines Wertpapiers/Index als Vergleichslinie, ab erstem Bestandstag an die Portfoliokurve angehängt; Verbraucherpreisindex als Sonderreihe. |
| Trades | `snapshot/trades/Trade` | offene/geschlossene Trades: Einstand/Ausstieg mit und ohne Gebühren/Steuern, G/V, Rendite, Haltedauer, IZF je Trade. Turnover = min(Käufe, Verkäufe) ÷ Ø Bewertung. |
| Perimeter | `snapshot/filter/*` | Gesamt, Konto, Depot, Depot + Referenzkonto, Wertpapier, Klassifizierung, „ohne Steuern“. Ein Übertrag aus dem Perimeter heraus wird dort zur Einlage/Entnahme. |
| Zeitraum | `ReportingPeriod` | letzte X Jahre/Monate/Tage/Handelstage, von–bis, seit, Jahr X, laufende Woche/Monat/Quartal/Jahr, Vorperioden. |

PP rechnet Beträge in ganzzahligen Cent, Renditen aber in `double`; fehlende Kurse ersetzt es durch den letzten bekannten Kurs; einen Zustand „unbekannt“ gibt es nicht.

## 2. Reiter „Berichte → Performance“ in PP (`ui/editor/Navigation.java`)

| Reiter | PP-Klasse | Darstellung | Datenquelle |
|---|---|---|---|
| Performance (Dashboard) | `DashboardView`, `WidgetFactory` | konfigurierbare Kacheln je Zeitraum/Perimeter | Vermögen, TTWROR, TTWROR p.a., IZF, Delta, absolutes Delta, Nettosparrate, investiertes Kapital, Max-Drawdown (+Dauer, aktuell, Drawdown-Diagramm), Volatilität (+p.a., Semi), Sharpe, Steuer-/Gebührenquote, Top-Beitragende, Heatmaps (Monats-/Jahresrendite, Erträge, Investitionen, Steuern, Gebühren), Ertragsdiagramme je Jahr/Quartal/Monat, Trade-Statistik, Allzeithoch/Abstand |
| Berechnung | `PerformanceView` | Unterreiter: Berechnung (Brückenbaum, FIFO/Ø umschaltbar), Vermögensaufstellung Anfang, Vermögensaufstellung Ende, Erträge, Erträge nach Konten, Steuern, Gebühren; CSV-Export je Unterreiter | `ClientPerformanceSnapshot` |
| Diagramm | `PerformanceChartView` | Linie kumulierte TTWROR; optional Balken je Woche/Monat/Quartal/Jahr; Vergleichsreihen (Konten, Depots, Wertpapiere, Klassen, Benchmarks, Verbraucherpreisindex) | `PerformanceIndex`, `Aggregation`, `SecurityIndex` |
| Rendite / Volatilität | `ReturnsVolatilityChartView` | Streudiagramm: x = Volatilität oder Semivolatilität, y = TTWROR oder IZF; je Datenreihe ein Punkt | `PerformanceIndex.getVolatility` |
| Wertpapiere | `SecuritiesPerformanceView` | Tabelle je Wertpapier mit wählbaren Spalten, Summenzeile, Filter aktiv/inaktiv | `LazySecurityPerformanceRecord` |
| Zahlungen | `PaymentsView` | Matrix Monat/Quartal/Jahr × Anlage, Balken, akkumuliert, Jahresübersicht, Buchungsliste; Modus Dividenden/Zinsen/Erträge/Steuern/Gebühren/Trades/Σ/Sparen; brutto/netto | `PaymentsViewModel` |
| Trades | `TradeDetailsView` | offene und geschlossene Trades mit G/V, Rendite, IZF, Haltedauer | `TradeCollector` |
| Vermögensaufstellung → Diagramm | `StatementOfAssetsHistoryView` | Geldzeitreihen: Gesamt, Transfers (kumuliert), investiertes Kapital, Delta, Dividenden/Zinsen/Erträge/Gebühren/Steuern je Tag und kumuliert | `StatementOfAssetsSeriesBuilder` |

## 3. Abgleich mit V10

- **Vorhanden:** Bestandsindex und `get_overview`; Kursmodell `save_market_price`/`get_market_values` (V10-59); FX-Modell `convert_currency` (V10-60) und EZB-Gegenprüfung (V10-40); Zahlungsstrom-Einordnung `classify_cash_flow` mit `external_inflow`/`external_outflow`/`internal_transfer`/`income`/`expense`/`unknown` (V10-61, teilweise); FIFO-Verkaufszuordnung (V10-63, teilweise); Kapitalmaßnahmen (V10-62, teilweise); `get_instrument_result` (V10-125); `get_depot_activity`; Reportverlauf mit Rendite laut Report und eigener SVG-Linie (V10-178).
- **Lücken:** tägliche Kurse/FX (V10-34/V10-44), Bewertungs-Tagesreihe je Perimeter, vollständige Einordnung externer Flüsse, Vorrang Reportbestand vs. „berechnet“ in der Bewertung, Rechengenauigkeit für Potenzen/IZF/Volatilität, gleitender Durchschnitt, Benchmarks, Risikokennzahlen, Tradeliste.
- **Zuordnung PP → V10:** Einlage/Entnahme = `external_inflow`/`external_outflow`; Übertrag = `internal_transfer` (im Teilperimeter externer Fluss); Dividende/Zinsen = `income`; Gebühren/Steuern = Komponenten bzw. `expense`.

## 4. Entscheidungen

Getroffen (Nutzer, 19. November 2026):

- **D1 Ablage:** Formeln und Regeln in dieser Datei, Aufgaben als V10-185 ff. in `TASKS.md`.
- **D2 Umfang:** alle PP-Reiter aus Abschnitt 2 (Berechnung, Diagramm und Kennzahlen, Rendite/Volatilität, Wertpapiere, Trades, Zahlungen, Vermögensverlauf, Kennzahlenübersicht).
- **D3 Kursquelle:** später entscheiden. Aufgaben ohne Tageskurse (Brücke an Stichtagen mit belegten Werten, Zahlungen, Trades, realisierte Ergebnisse) können vorher laufen; alles mit täglicher Bewertung (TTWROR, Drawdown, Volatilität, Diagramm) wartet auf V10-188.
- **D4 Kurslücke:** letzten bekannten Kurs fortschreiben und das Ergebnis als „berechnet“ kennzeichnen (Kursdatum sichtbar). Kein Kurs vor dem Tag → unbekannt.

Getroffen für die Berechnungsbrücke V10-192 (Nutzer, 19. November 2026):

- **D5 Bewertungskurs:** letzter Kurs am/vor dem Stichtag aus Marktkurs, Finanzreport (Kurs bzw. Kurswert ÷ Stück) oder Kauf/Verkauf (Kurswert ohne Gebühren/Steuern ÷ Stück); fortgeschrieben = „berechnet“ mit Kursdatum.
- **D6 Umfang:** Konten wählbar, Standard alle Konten inkl. Girokonten (wie PP).
- **D7 Einordnung:** feste Regeln aus belegten Merkmalen, Rest performanceneutral mit Anzahl als Hinweis (Abschnitt 6).
- **D8 Realisiert:** PP-Methode (Perioden-FIFO, Basis = Wert am Anfangsstichtag bzw. Kurswert des Kaufs im Zeitraum).
- **D9 Erster Depotreport im Zeitraum:** nicht gebuchte Stücke = performanceneutrale Einlieferung zum Reportwert am Reporttag (wie eine Eröffnung).
- **D10 Buchungsart:** Parserauftrag 4.37 (Buchungsart der Finanzreportzeilen) und V10-208 (Buchungsart speichern, über die Nachauswertung gespeicherter Belege nachträglich füllen, in der Brücke nutzen).

Offen (vor dem jeweiligen Auftrag fragen, nicht selbst entscheiden):

- **E5 Genauigkeit:** TTWROR kumuliert ist als exakter Bruch möglich; Annualisierung, IZF und Volatilität brauchen Näherung. Zulässig z. B. `Decimal` mit fester Stellenzahl nur für diese Kennzahlen?
- **E6 Kostenmethode:** nur FIFO (vorhanden) oder zusätzlich gleitender Durchschnitt wie PP?
- **E7 Unklassifizierte Geldbewegungen** (`unknown`) im Zeitraum: Rendite sperren oder unter Vorbehalt anzeigen?
- **E8 Basiswährung/FX:** EUR fest? EZB als Standard-FX-Quelle?
- **E9 Steuern:** nach Steuern, vor Steuern (PP-Filter „ohne Steuern“) oder beides? Dividenden im Wertpapier-IZF brutto wie PP?
- **E10 Vergleichsreihen:** Benchmarks, Verbraucherpreisindex, risikofreier Zins für Sharpe – gewünscht, Quelle?
- **E11 Diagramme:** weiter eigenes SVG (wie V10-178) oder Chartbibliothek?
- **E12 Perimeter:** Gesamt, je Bank, je Depot, Depot + Verrechnungskonto, Wertpapier – Reihenfolge? Klassifizierungen gibt es in V10 noch nicht.
- **E13 Dashboard:** feste Kennzahlenseite oder frei konfigurierbare Kacheln wie PP?

## 5. Regeln für die Umsetzung

- Rechnung nur im Kern/Anwendungsschicht; Templates zeigen DTOs (keine Aggregation in HTML/JS).
- Beträge exakt; Rundung nur an der Anzeige (`ROUND_HALF_UP`). Näherungswerte nach E5 ausdrücklich als solche im DTO kennzeichnen.
- Jede Kennzahl trägt Zeitraum, Perimeter, Währung, Vollständigkeit (belegt/berechnet/unbekannt) und Kurs-/FX-Datenstand. Unbekannt nie als 0 in Summen oder Diagrammen.
- Depotbestand: bestätigter Report am Stichtag hat Vorrang; danach Fortschreibung als „berechnet“ (AGENTS.md).
- Bewertungsreihe aus Bestandsindex und Kursreihen, nicht durch erneutes Summieren aller Buchungen.
- Golden-Fälle mit handgerechneten Sollwerten; Abnahme per Gegenrechnung desselben synthetischen Profils in PP (V10-207). Keine echten Portfoliodaten in Tests/Doku.

## 6. Berechnungsbrücke V10-192 – umgesetzte Regeln

Code: `domain/performance.py` (Einordnung, Perioden-FIFO), `infrastructure/performance_bridge.py` (Datensammlung, Zusammenbau), Tests `tests/test_performance_bridge.py`.

**Zeitraum:** Anfangswert = Stand am Ende von `date_from`; Bewegungen mit Wirksamkeitsdatum der Position im Bereich (`date_from`, `date_to`]; Endwert = Stand am Ende von `date_to`.

**Bewertung:** Geldkonten aus `get_overview`; ohne Indexstand vor der ersten Buchung 0, unbekannter Stand bleibt unbekannt. Depotpositionen aus `get_depot_holdings` (Report am Stichtag mit Kurswert = belegt; sonst Stück × Kurs nach D5). **Seit 29. Dezember 2026 (Nutzerentscheidung):** Anfangs- und Endwert der Brücke sowie der Depotwert der Rendite am Stichtag übernehmen Kurs und Umrechnung des Depotbestands; je Wertpapier gilt ein Kurs für alle gewählten Depots. Nur wenn der Bestand keinen Wert hat, gilt die eigene Kurssuche. Die Monatsrenditen (TTWROR) und die Rendite je Wertpapier behalten ihre Kursregel an Anfang und Ende jedes Monats, damit der Regelwechsel keinen scheinbaren Gewinn erzeugt; ihr Endwert kann deshalb leicht vom Depotwert abweichen. Fremdwährung nur mit gespeichertem Wechselkurs am/vor dem Tag, sonst unbekannt.

**Einordnung eines Vorgangs** (nur belegte Merkmale, keine Texterkennung), erste zutreffende Regel:

1. Kapitalmaßnahme → keine Geldwirkung; realisierter Kurserfolg der betroffenen Wertpapiere nur ohne Verkauf belegt.
2. `BUY` → Kauf; `SELL`/`REDEMPTION` → Verkauf; `DIVIDEND`/`INTEREST`/`DISTRIBUTION`/`INCOME` oder Dividendenstorno → Ertrag.
3. Zahlungsstrom-Einordnung: interner Übertrag/externer Zu-/Abgang → neutral; `income` → Ertrag; `expense` → Gebühren.
4. Nur Stückpositionen (Übertrag, Einlieferung, Stückeröffnung) → Ein-/Auslieferung zum Kurs des Tages (neutral, FIFO-Zu-/Abgang).
5. Geldbuchung mit Wertpapierzuordnung und Verkaufsbeleg → Verkauf; mit Steuermitteilungsdetail (`other`) und Gutschrift → Ertrag.
6. Gebührenkomponente → Gebühren (z. B. Verwahrentgelt); Steuerkomponente: Gutschrift → Ertrag (Zinsen/Kupon), Belastung → Steuern.
7. Belastung mit Wertpapierzuordnung → Kauf ohne Stückzahl (Hinweis `purchase_without_quantity`).
8. Gutschrift mit Wertpapierzuordnung ohne weiteres Merkmal → neutral (Hinweis `untyped_security_credit`, nicht als Verkauf oder Ertrag geraten).
9. Rest → neutral (Hinweis `unclassified`); Eröffnungen im Zeitraum → neutrale Einlage (Hinweis `opening_in_period`).

**Beträge:** Kurswert Kauf = −Geld − Gebühren − Steuern, Verkauf = Geld + Gebühren + Steuern. Ertrag = Geldgutschrift + Steuern + Gebühren (geldbasiert, damit die Brücke exakt schließt). Bei Gebühren-/Steuerbuchungen ist die Geldbewegung maßgeblich; abweichende Komponenten → Hinweis `component_mismatch`. Erträge, Gebühren und Steuern zählen, wenn das Geldkonto im Umfang liegt oder der Vorgang einem Depot im Umfang zugeordnet ist (PP: Dividende eines Depots ohne Konto = Ertrag + Entnahme).

**Steuer zu Erträgen (Nutzerentscheidung 19. November 2026):** Liegt eine Abrechnung oder Steuermitteilung vor (Ertragsvorgang, Dividendenstorno, Steuer- oder Steuermitteilungskomponente), gilt fehlende Steuer als 0 laut Beleg. Sonst ist die Steuer unbekannt: Ertrag zählt netto, Erträge und Steuern sind unvollständig (Hinweis `income_tax_unknown`), die Brücke schließt weiter exakt. Auf der Buchungsseite lässt sich „keine Steuer einbehalten“ manuell bestätigen und wieder aufheben (Migration 0050 `income_tax_confirmations`, Änderungsprotokoll `income_tax_confirmation`); danach gilt die Steuer als 0.

**Neutral:** jeweils die Differenz zwischen Geldwirkung im Umfang und den zugeordneten Kategorien. Beispiel nur Depot: Kauf = Einlage inklusive Gebühren, Verkauf = Entnahme, Dividende = Ertrag mit Entnahme.

**Kurserfolg je Wertpapier:** gesamt = Endwert − Anfangswert − (Käufe − Verkäufe ± Ein-/Auslieferungen); realisiert aus Perioden-FIFO; unrealisiert = gesamt − realisiert. Fehlt die Aufteilung (z. B. Verkauf nach Kauf ohne Stückzahl), ist der Gesamtbetrag trotzdem belegt: Er steht als unvollständig beim unrealisierten Kurserfolg (Hinweis `realized_split_unknown`), bei vollständig abgegebenen Wertpapieren beim realisierten. Unbekannt bleibt er nur, wenn ein Wert oder Betrag fehlt; dann bleibt ein ausgewiesener Rest (`difference`).

**Ein- und Auslieferungen in der Brücke (V10-451, 29.12.2026):**

- Eine Eröffnung nennt den ganzen Bestand. Als Zufluss zählen nur die Stücke, die im Depot noch nicht gebucht waren.
- Ohne Kurs der letzten 7 Tage gilt der früheste Kurs bis 7 Tage danach, wie in der Monatsrendite.
- Stücke zu Käufen, die nur als Geldbuchung vorliegen, sind kein zweiter Zufluss; ihr Einstand ist der gezahlte Betrag.
- Fusion und Umtausch von genau einem in genau ein anderes Wertpapier geben den Einstand weiter und erzeugen keinen Kurserfolg.

Die Monatsrechnung (investiertes Kapital, TTWROR, IZF) zählt eine Eröffnung ebenso nur mit den noch nicht gebuchten Stücken (V10-454, 29.12.2026). Stücke zu Käufen, die nur als Geldbuchung vorliegen, sind dort kein zweiter Kapitalzufluss, auch wenn nach dem Barkauf schon weitere Käufe mit Stückzahl gebucht wurden. Damit ist Depotwert − investiertes Kapital gleich dem Kurserfolg der Brücke über alle Depots seit Beginn, solange alle Bewegungen bewertet sind.

**Währungsgewinne Cash:** je Fremdwährungskonto Endwert − Anfangswert − Bewegungen, alles in Berichtswährung.

**Erster Depotreport im Zeitraum (D9):** Reportbestand − gebuchter Bestand am Reporttag = Ein-/Auslieferung zum Reportwert je Stück (neutral, FIFO-Zu-/Abgang, Hinweis `first_report_inflow`). Gab es bis dahin im Zeitraum Käufe ohne Stückzahl für dieses Depot und Wertpapier, bleibt der Wert unbekannt (`first_report_inflow_unknown`).

**Bekannte Grenzen (Stand 19. November 2026):** Wertpapierkäufe aus Kontobuchungen haben keine Stückzahl; zwischen Kauf und nächstem Report fehlt der Bestand im Endwert. Die Parser-Buchungsart je Geldposition wird seit V10-208 gespeichert und in der Einordnung nach der manuellen Einordnung und vor den Ersatzregeln 5–9 genutzt; Finanzreport-Kupon- und Wertpapierzeilen sind seit Parser 0.18.0 typisiert (Auftrag 4.37). Mehrfach gleiche Buchungen (Betrag, Tag, Konto) bleiben ohne Buchungsart. Messung auf Profilkopie (19. November 2026, ca. 13.500 Kontobuchungen, Zeitraum zehn Monate): 1,6 s.

## 7. Rendite je Wertpapier (V10-399)

Code: `application/instrument_returns.py`, Monatswerte aus `performance_bridge.build_instrument_returns`; Tests `tests/test_instrument_returns.py`.

- **Zeitraum:** der letzte Abschnitt, in dem jeder Monat bewertbar ist (Kurs, Stückzahl, Beträge und Kategorien belegt). Beginnt er nach dem ersten Kauf, zählt der damalige Kurswert als Einsatz und die Anzeige nennt „Zeitraum unvollständig“.
- **Gewinn:** Kursgewinn + Dividenden − Gebühren − Steuern, auch aus verkauften Stücken. Depotentgelte ohne Wertpapierbezug fehlen.
- **TTWROR:** Verkettung von Handel zu Handel; am Handelstag wird zum Handelskurs bewertet. Dividenden erhöhen, Gebühren und Steuern mindern. Monate mit Umtausch oder Fusion rechnen mit Modified Dietz über die gehaltenen Tage.
- **IZF:** Zinssatz, bei dem Käufe, Verkäufe, Erträge und Kosten den Endwert ergeben.
- **Jahreswerte:** erst ab 365 Tagen, sonst leer.
- **Kette:** Umtausch, Fusion und Abspaltung verbinden Wertpapiere; der Wert geht ohne Geldfluss über.
