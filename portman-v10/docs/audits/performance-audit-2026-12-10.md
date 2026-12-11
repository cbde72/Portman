# Performance-Audit V10

Stand: 10.12.2026

## Umfang und Messaufbau

Untersucht wurden das Dashboard, die Gewichtung/Performance Map und der kalte Lauf
von `get_period_returns`. Alle Messungen liefen auf temporären Kopien des
Web-Testprofils `data/web-test-neu-2026-11-25-v034`; das Ausgangsprofil wurde
nicht verändert. Die Kopien wurden nach jedem Lauf entfernt. Das Profil enthält
16.626 Ereignisse, 17.733 Positionen, 76 Instrumente und erzeugt 218
Monatsperioden.

Für A/B-Vergleiche wurden zwei frische Kopien derselben Daten verwendet. Die
Referenzrechnung kam aus `HEAD`, die optimierte Rechnung aus dem Arbeitsstand.
Die zurückgegebenen `PortfolioReturns` wurden vollständig verglichen. Da
Startzeit und Betriebssystem-Cache die uninstrumentierten Messungen beeinflussen,
sind die Ergebnisse Stichproben und keine Laufzeitgarantie. `cProfile` erhöht
die Laufzeit und erfasst die Arbeit in den Worker-Threads nicht separat.

## Änderungen und Ergebnisse

### Dashboard: Gewichtung nicht doppelt laden

`/neu` ermittelt die Gewichtung für Depotwert und Ring. Die anschließende
Dashboardberechnung lud dieselben Holdings erneut, um den Depotwert für die
Wertzuwachsquote zu erhalten. `PortfolioWeighting` trägt nun zusätzlich den
Kontenumfang. `get_dashboard_returns` verwendet die bereits geladene Gewichtung
nur dann erneut, wenn Kontenumfang, Stichtag, Währung und Revision übereinstimmen.
Bei Abweichung wird wie bisher neu geladen.

Im fertigen Dashboard-Request wurde ein Gewichtungsabruf statt zwei beobachtet.

### Gewichtung und Performance Map: unnötige Kosten/Evidenz überspringen

Beide Ansichten brauchen den aktuellen Kurswert, nicht den FIFO-Einstand oder
die Finanzbeleg-Evidenz eines Reports. Der Holdings-Aufruf lässt für diese
beiden Kernmethoden FIFO-Kostenberechnung und Evidenzabfragen aus. Die Standard-
parameter bleiben eingeschaltet; andere Ansichten behalten ihr bisheriges
Verhalten.

Messungen auf frischen Kopien:

- Gewichtung allein: 611 ms → 181 ms; die Gewichtungsdimensionen waren gleich.
- Gewichtung und Performance Map zusammen: 678 ms → 315 ms; die Dimensionen und
  die Performance Map waren gleich.

### Monatsrendite: Ereignisdaten in Jahresblöcken laden

Der bisherige Monatslauf lud Ereignisse, Positionen, Komponenten, Zuordnungen
und Klassifizierungen je Monat. Die Monatszuordnung wurde bereits vorher in
einer gemeinsamen Abfrage bestimmt. Jetzt werden die vollständigen Ereignisdaten
für jeweils zwölf Monate einmal geladen und den Monatsbrücken zugeordnet. So
fielen die SQL-Ladegruppen im Profil von 218 auf 19. Die Monatsdaten bleiben
separat berechnet; die Speicherbelegung ist auf einen Jahresblock begrenzt.

Der A/B-Vergleich ergab identische Ergebnisse über alle 218 Monatsperioden,
Quartale, Jahre und Kapitalmonate. Ein uninstrumentierter Lauf sank von 8,88 s
auf 7,56 s. Ein weiterer Lauf maß 9,50 s → 7,29 s.

### Monatsbestände: Indexprüfung einmal ausführen

`get_depot_holdings` prüfte vor jedem Stichtag, ob der Bestandsindex veraltet
war. Der Monatslauf prüft/repariert den Index jetzt einmal vor dem parallelen
Lesen und kennzeichnet die anschließenden Bestandsabfragen als bereits geprüft.
Die übliche Prüfung bleibt für alle anderen Aufrufer aktiv. Ein gleichzeitiger
Datenwechsel wird weiterhin über den Revisionsvergleich am Ende der
Renditerechnung erkannt.

### Monatsbestände: unnötige Export-Einstandssuchen auslassen

Der Pfad `include_costs=False` suchte trotz seines Zwecks noch je Reportposition
nach gleich- oder vorherdatigen CSV-Export-Einständen. Diese Abfragen werden im
kostenfreien Pfad übersprungen; mit dem Standard `include_costs=True` bleibt die
Einstandslogik unverändert.

Finaler A/B-Lauf gegen `HEAD`: 8,54 s → 6,94 s (**18,8 % schneller**), bei
identischen Rendite- und Kapitaldaten. Ein anderer Lauf maß 8,39 s → 7,19 s
(14,3 % schneller), was die Streuung der lokalen Stichproben zeigt.

### Workerzahl der Monatsbestände

Auf derselben Profilkopie waren die Ergebnisse bei 1, 2, 4 und 8 Workern gleich.
Vor dem Evidenz-Skip betrugen die Zeiten 6,27 s, 4,71 s, 3,52 s und 4,68 s.
Vier Worker blieben die schnellste Variante; die Threadzahl wurde nicht
geändert. Nach dem Evidenz-Skip maß der finale Lauf mit vier Workern 3,33 s für
219 Stichtage und 5.230 gelieferte Positionen.

## Abschlussprofil und nächster Engpass

Das aktuelle instrumentierte Kernprofil ergab 11,9 s einschließlich
Profileraufschlag. Kumulative Werte: Monatsendbestände 5,4 s, Brückenaufbau
3,6 s, Ereignisladen 1,5 s und Ereignisverarbeitung 1,3 s. Kumulative Werte
überlappen; die Workerzeit wird im Hauptthread-Profil nicht vollständig
aufgeschlüsselt. Die separate Worker-Messung deutet weiterhin auf die
Monatsbestandsabfrage als größten verbleibenden Ansatzpunkt.

Die Testsuite wurde nicht ausgeführt. Syntaxprüfung, Ruff und `git diff --check`
waren sauber. Es wurden keine Produktivdatenbanken verändert.
