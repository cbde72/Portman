# Vorschlag: V10 schneller machen

Stand: 24. Dezember 2026, ergänzt am 28. Dezember 2026. Gemessen auf dem PC des Nutzers, teils am laufenden Programm (während Tests liefen), teils auf einer Kopie der Datenbank ohne Hintergrundrechnung. Datenbank rund 430 MB, Rechenstand rund 425 MB.

## Ergebnis der Messung

| Seite | laufendes Programm | Kopie |
|---|---|---|
| Dashboard | 0,8–1,4 s | 0,6 s |
| Depotbestand | 0,3–0,6 s | – |
| Portfolioanalyse | 0,2–1,3 s | – |
| Buchungen | 0,4–0,6 s | – |
| Hintergrund | **15,7 s** (eine Messung) | 0,8 s |
| Optimierung | **12,8 s** (eine Messung) | 5,5–6,2 s, **jetzt 0,2–0,7 s** |

## Umgesetzt

**Optimierung (V10-370):** Die Seite las den Wechselkurs für jeden einzelnen Kurstag einzeln, über 5.000 Abfragen je Aufruf. Jetzt liest sie ihn je Währung einmal. In 240 Vergleichen mit vorhandenen Kursreihen gab es keine Abweichung.

**Historische Rechnung nur bei geändertem Rechencode (V10-376):** Früher verwarf jede Programmänderung alle rund 9.300 gespeicherten Ergebnisse. Jetzt zählt nur Code, den die vorberechneten Ansichten erreichen können. Nachgerechnet an den zwölf jüngsten Änderungen am Kern: acht hätten nichts neu berechnet. Ein Test vergleicht die Auswahl mit den Funktionen, die ein Rechenlauf tatsächlich ausführt; dasselbe geschah einmalig an einer Kopie der echten Datenbank mit 678 Funktionen. Nach dem Einspielen wird einmal alles neu berechnet. Eine unabhängige Prüfung steht aus.

**Hintergrundrechnung pausiert (V10-375):** Bis 30 Sekunden nach dem letzten Seitenaufruf ruht die historische Rechnung.

**Seite „Hintergrund“ (V10-375):** 0,8 s und 410 KB → rund 0,1 s und 30 KB (Kopie der Datenbank). Einzelheiten eines Laufs laden beim Aufklappen.

**Importliste (V10-378):** Jede Seite fragt sie für die Navigation ab. 26 → 15 ms und nur noch einmal je Aufruf; Inhalt bei fünf Filtern unverändert.

**Langsame Abfragen (V10-436, 28. Dezember 2026):** Gemessen an einer Kopie der Datenbank, in Sekunden; 142 Berechnungen alt gegen neu ohne Abweichung.

| Seite | vorher | nachher |
|---|---|---|
| Belege erneut einlesen (vorher am laufenden Programm) | 2,4 | 0,3 |
| Importdetails nach Rücknahme | 0,80 | 0,13 |
| Überträge | 0,71 | 0,22 |
| Zuordnungen | 0,55 | 0,20 |
| Steuern | 1,04 | 0,66 |
| Freistellung | 1,59 | 0,80 |
| Vorabpauschale | 0,71 | 0,52 |
| Überblick in der Portfolioanalyse | 0,63 | 0,47 |

Erster Aufruf ohne gespeicherte Ergebnisse, etwa nach einer Programmaktualisierung: Dividenden 6,4 → 4,3, danach Steuern 15,8 → 6,7, Haushaltsbuch 2,2 → 1,3, Depotbestand 2,3 → 1,1. Zusätzliche Datenbankindizes brachten dabei fast nichts; das Schema bleibt unverändert.

**Optimierung und Vergleichsliste (V10-445, 28. Dezember 2026):** Optimierung 0,50 → 0,15 s: Die Kurstage zählt jetzt die Datenbank, 246 Vergleiche alt gegen neu ohne Abweichung. Antwortet der Datenserver nicht, wartet die Vergleichsliste nur noch einmal statt zweimal.

## Offen: Datenbankverbindungen wiederverwenden

Je Seite öffnet das Programm bis zu 60 Verbindungen; jede kostet rund 2 ms, weil SQLite dabei das Schema neu liest. Versuch an einer Kopie, warme Aufrufe in ms:

| Seite | jetzt | mit Wiederverwendung |
|---|---|---|
| Dashboard | 319 | 212 |
| Steuern | 745 | 545 |
| Depots | 260 | 149 |
| Vermögensübersicht (bisherige Oberfläche) | 98 | 54 |
| Portfolioanalyse | 56 | 36 |

Betrifft jeden Datenbankzugriff, auch Buchen, Serverabgleich und Sicherung (dort muss die Datei frei sein). Deshalb nur für lesende Seitenaufrufe, mit unabhängiger Prüfung.

## Geprüft und verworfen

- **Compiler (Cython, mypyc, Nuitka) oder C:** Bei den meisten Seiten entfällt der größte Teil der Zeit auf SQLite, das bereits in C geschrieben ist. Der eigene Python-Code macht warm meist 10 bis 35 % aus.
- **Andere Datenbank:** Die einzelne Abfrage dauert auf offener Verbindung unter 0,1 ms. Ein Datenbankserver käme mit hunderten kleinen Abfragen je Seite durch die Übertragung eher langsamer weg.

## Nicht umgesetzt: Dashboard in Teilen laden

Ohne gleichzeitige Hintergrundrechnung braucht das Dashboard rund 0,35 s. Nachgeladene Kacheln verschöben den Inhalt, während die Seite beim Anklicken stehen bleiben soll (V10-374). Der frühere Eindruck kam vor allem von der gleichzeitig laufenden historischen Rechnung.

## Offener Vorschlag

**Antworten komprimieren.** Am Portman-Server erledigt das bereits Caddy; offen nur für den PC, wo es kaum spürbar ist. Dashboard 149 → 27 KB, Depotbestand 187 → 19 KB. Am PC kaum spürbar, am Handy deutlich. Aufwand klein. Sinnvoll zusammen mit dem [Handyzugriff](Handyzugriff.md).
