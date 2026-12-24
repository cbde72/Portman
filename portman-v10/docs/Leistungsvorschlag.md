# Vorschlag: V10 schneller machen

Stand: 24. Dezember 2026. Gemessen auf dem PC des Nutzers, teils am laufenden Programm (während Tests liefen), teils auf einer Kopie der Datenbank ohne Hintergrundrechnung. Datenbank rund 430 MB, Rechenstand rund 425 MB.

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

## Vorschläge nach Nutzen

1. **Historische Rechnung nicht bei jeder Programmänderung wiederholen (größter Hebel).** Jede Änderung an einer Python-Datei außerhalb der Weboberfläche macht alle rund 9.300 gespeicherten Ergebnisse ungültig, auch wenn nur der Onlineabruf oder die Sicherung geändert wurde. Am 23. und 24. Dezember rechnete der Hintergrund dadurch rund zwei Stunden Monatsenden neu; währenddessen sind alle Seiten langsamer. Vorschlag: nur noch Module zählen, die Ergebnisse berechnen. Ein Test muss sicherstellen, dass kein Rechenmodul fehlt, sonst blieben veraltete Zahlen stehen. Aufwand mittel, unabhängige Prüfung nötig.
2. **Hintergrundrechnung pausieren, solange du Seiten öffnest.** Der historische Lauf wartet dann etwa 30 Sekunden nach dem letzten Seitenaufruf. Aufwand klein.
3. **Seite „Hintergrund“ entlasten.** Sie liest bei jedem Aufruf die Angaben zu allen historischen Ergebnissen und ist rund 410 KB groß. Vorschlag: Zusammenfassung zwischenspeichern, Laufdetails erst beim Aufklappen laden. Aufwand klein.
4. **Dashboard in Teilen laden.** Zuerst Vermögen und Wertentwicklung, danach Cash, Aktivitäten und Kennzahlen. Die Liste der Importe wird derzeit zweimal, die der Depotbewegungen sechsmal gelesen; einmal je Aufruf genügt. Erwartung nach dem Messprofil: etwa 0,1–0,2 s weniger Rechenzeit, dazu eine früher sichtbare Seite. Aufwand mittel.
5. **Antworten komprimieren.** Dashboard 149 → 27 KB, Depotbestand 187 → 19 KB. Am PC kaum spürbar, am Handy deutlich. Aufwand klein.

Empfohlene Reihenfolge: 2 und 3 zusammen, dann 1, danach 4. Punkt 5 mit dem [Handyzugriff](Handyzugriff.md).
