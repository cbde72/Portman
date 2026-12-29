# V10 als Windows-Hintergrundanwendung (Entwurf, 12. Dezember 2026)

Ziel: Portman V10 läuft ohne Konsolenfenster im Hintergrund, die Weboberfläche bleibt unter
`http://127.0.0.1:8765/neu/` erreichbar, und wiederkehrende Abrufe laufen selbsttätig – aber
**nichts wird ohne Prüfung gebucht** (Grundsatz „prüfen vor buchen“).

## Bausteine

| Baustein | Ort | Aufgabe |
|---|---|---|
| Tray-Startpunkt | `src/portman_v10/tray.py`, `start_v10_tray.ps1` | Kompositionswurzel: Store, Workflow, Web-App, Scheduler; waitress auf 127.0.0.1; Tray-Symbol mit „Web-GUI öffnen“ (bisherige Oberfläche, `/`), „Web-GUI Neu“ (`/neu/`, Doppelklick), „Status“, „Neu starten“, „Beenden“ |
| Einzelinstanz | `tray.py` | benannter Windows-Mutex je Profil; zweiter Start öffnet nur den Browser und endet |
| Scheduler | `src/portman_v10/infrastructure/background.py` | ein Daemon-Thread, Läufe je Auftrag mit eigenem Intervall, Protokoll als JSON-Zeilen im Profil |
| Anzeige | `/neu` (Hinweisleiste), `/neu/hintergrund` (Läufe) | nur über `BackgroundService` aus `application/contracts.py` |

Die Weboberfläche importiert weiterhin keine Infrastruktur (`tests/test_web_architecture.py`); der
Scheduler bekommt die Anwendungsschnittstelle (`ApplicationService`) übergeben und schreibt nur über
deren Methoden (`upload_document`, `start_import`, `fetch_api_prices`).

## Profilablage

Alles liegt im Profilverzeichnis (`PORTMAN_V10_WEB_DATA`), damit Test- und Echtprofil getrennt bleiben:

- `hintergrund.json` – Einstellungen (in `/neu/hintergrund` oder von Hand gepflegt; fehlt sie, laufen keine Ordnerläufe):
  ```json
  {"belegordner": ["D:/Belege/Eingang"], "ordner_minuten": 15, "kurse_minuten": 360, "kurse": true}
  ```
- `hintergrund/protokoll.jsonl` – je Lauf eine Zeile: Auftrag, Beginn, Ende, Ergebnis, Zähler, Fehlertext.
- `hintergrund/belege.json` – Ordnerlauf-Gedächtnis: SHA-256 → erster Fund, Dateiname, Import-ID.
- `hintergrund/tray.log` – technische Meldungen des Tray-Prozesses (pythonw hat keine Konsole).

Keine Schemaänderung der Datenbank in Stufe 1.

## Aufträge

1. **Kurse/Wechselkurse** (`kurse`): ruft `fetch_api_prices(heute)` – derselbe Weg wie „Kurse abrufen“
   (lokale Kurs-API/Datenserver, EZB-Kurse aus dem Markt-Cache). Ohne eingerichtete Kurs-API
   (`PORTMAN_V10_FX_API_URL`) wird der Lauf als „nicht eingerichtet“ protokolliert. Kurse sind
   Marktdaten, keine Buchungen.
2. **Belegordner** (`ordner`): je konfiguriertem Ordner die `*.pdf` (nicht rekursiv), SHA-256 bilden;
   bekannt ist ein Hash, wenn er im Gedächtnis steht oder ein Dokument mit diesem Hash gespeichert ist
   (`find_document_by_sha256`). Neue Dateien werden hochgeladen und gemeinsam als **ein Import** gestartet;
   der Importjob endet bestenfalls in `needs_review`. Übernommen wird nur durch den Nutzer in der Oberfläche.
   Dateien, die sich noch ändern (Größe/Zeit jünger als 30 s), warten auf den nächsten Lauf.
3. **Online-Abgleich** (`online`): nur Schnittstelle `OnlineSyncSource` und Protokolleintrag „nicht
   eingerichtet“. Zugangsdaten später ausschließlich aus dem Windows-Anmeldetresor; TAN/SCA immer durch
   den Nutzer, daher nie unbeaufsichtigt. Die Module `infrastructure/online_*_banking.py` bleiben unberührt.

Fehlertoleranz: `sqlite3.OperationalError: database is locked` (auch eingepackt als `ApplicationError`
mit dieser Ursache) → bis zu drei Wiederholungen mit 2/4/8 s Abstand, danach Lauf „fehlgeschlagen“
protokolliert; der nächste Intervalllauf versucht es erneut. Revisionsprüfung: Stufe 1 übernimmt nichts,
erzeugt also keine revisionsgeschützten Änderungen; Upload und Importstart sind über Hash bzw. neue
Import-ID gegen Doppelanlage geschützt. Spätere Hintergrund-Schreibzugriffe mit Revision lesen die
Revision unmittelbar vorher und behandeln `REVISION_CONFLICT` wie „locked“ (neu lesen, erneut versuchen).

## Anzeige

`/neu` zeigt „N neue Belege zu prüfen“, wenn Importe des Ordnerlaufs noch offen sind
(Jobstatus `queued`, `running` oder `needs_review`); Link auf `/neu/hintergrund` mit den Importen und
den letzten Läufen. Tray „Status“ zeigt dieselbe Zusammenfassung als Benachrichtigung.

## Start und Autostart

- `start_v10_tray.ps1` startet `pythonw -m portman_v10.tray` und kehrt sofort zurück. Profil: `-Profil`, sonst
  `PORTMAN_V10_WEB_DATA`, sonst die im Tray gewählte Datenbank, sonst `data\web-test`.
- Tray-Menü **„Datenbank“** (15. Dezember 2026): listet die Profilordner unter `data\` mit `v10.sqlite`
  (Sicherungsdateien `v10.vor-*.sqlite` nie), das laufende ist angehakt. Eine andere Wahl wird in
  `data\tray-profil.json` gemerkt (nicht versioniert); der Tray startet sofort mit ihr neu und nimmt sie auch beim
  nächsten Start ohne `-Profil`. Ein mit `-Profil` angelegter Autostart bleibt bei seinem Profil.
- Autostart wird **nicht** automatisch eingetragen. Anleitung: Verknüpfung auf
  `powershell.exe -WindowStyle Hidden -File …\start_v10_tray.ps1` in `shell:startup` ablegen,
  oder `start_v10_tray.ps1 -Autostart` (optional, legt genau diese Verknüpfung an; `-KeinAutostart` entfernt sie).

## Stufen

1. (umgesetzt) Tray, Einzelinstanz, Scheduler mit Kurs- und Ordnerlauf, Anzeige, Platzhalter Online.
2. (umgesetzt) Einstellungen in `/neu/hintergrund` bearbeiten (`save_background_settings`, Revision = Prüfsumme der
   Datei, unbekannte Schlüssel bleiben erhalten); „Ordner jetzt durchsuchen“ / „Kurse jetzt abrufen“
   (`request_background_run`, weckt den Thread, unabhängig vom Intervall); Tray-Benachrichtigung „N neue Belege zu
   prüfen“ nach einem Ordnerlauf mit neuen Belegen.
3. (umgesetzt) Rechenergebnisse für die Ansichten vorberechnen und dauerhaft ablegen – siehe unten.
4. (zurückgestellt, Nutzerentscheidung 13. Dezember 2026) Online-Abgleich an die Bankmodule anbinden (Tresor, SCA durch
   Nutzer, Ergebnis nur als Vorschau).

## Stufe 3: Vorberechnete Ansichten (13. Dezember 2026)

Nutzerauftrag: Die Rechnungen, die beim Wechsel der Webansicht laufen, sollen zwischengespeichert werden. Die
Hintergrundanwendung rechnet sie und beginnt neu, sobald sich Bestände oder Kurse ändern. Nach einem Neustart ist der
letzte Stand sofort wieder da. SQL-Views sind dafür ungeeignet: SQLite-Views speichern nichts, und die Rechnung
(exakte Brüche, FIFO, Brücke) liegt in Python.

### Messung (Profilkopie per SQLite-Backup, 396 MB, Windows 11, 13. Dezember 2026)

| Rechnung (Ansicht) | kalt | warm (gleicher Datenstand) | nach Datenänderung |
|---|---|---|---|
| Monatsrenditen `get_period_returns` (Dashboard, Reiter Rendite; läuft schon als Hintergrund-Thread der Seite) | 4,9 s | 0,0 s | 10,1 s |
| Dashboard-Rendite `get_dashboard_returns` | 2,5 s | 0,1 s | 2,2 s |
| Berechnungsbrücke seit Beginn `get_performance_bridge` (u. a. Reiter Gebühren beim ersten Aufruf 3,1 s) | 2,2 s | 0,0 s | 2,0 s |
| Reiter Steuern (Seite): `forecast_advance_tax` 2,3 s + `get_tax_analysis` 1,0 s, **ohne Zwischenspeicher** | 3,6 s | 3,7 s | 3,6 s |
| Optimierung (Kurscache `market_cache.sqlite`) | 1,9 s | 1,3 s | – |
| Depotbestand, Gewichtung, Kapital, Trades, Performance-Karte | ≤ 0,5 s | ≤ 0,5 s | ≤ 0,5 s |

Der vorhandene Zwischenspeicher (`performance_bridge.py`, je Store 8 Ergebnisse, Stempel = Datenrevision + Fingerabdruck
`position_cash_types`) hilft nur im laufenden Prozess und ist nach jedem Neustart und jeder Datenänderung leer.

### Was vorberechnet wird

Die Rechnungen über 1 s aus der Tabelle: Monatsrenditen, Dashboard-Rendite (als Ganzes, damit ein alter Stand in sich
stimmig bleibt; enthält die Brücke seit Beginn), ETF-/Fondsgebühren, Steuern (Vorabpauschalen-Prognose und
Steueranalyse je Steuerjahr). Auswahl: Stichtag heute, „alle Depots“ und jedes Depot
einzeln, Steuern für das laufende und das Vorjahr. Andere Auswahlen (älterer Stichtag, Filter) rechnen wie
bisher bei Bedarf. Optimierung später, weil sie vom Kurscache statt von der Datenbank abhängt.

### Ablage und Stempel

- Dauerhafte Ergebnisablage, beschrieben nur vom Hintergrund, gelesen über die Anwendungsschnittstelle (die Oberfläche
  rechnet weiterhin nichts selbst). Eigene Datei `rechenstand.sqlite` neben `v10.sqlite` (Nutzerentscheidung) – abgeleitete
  Daten, jederzeit löschbar, keine Schemamigration der Fachdatenbank, nicht in Sicherungen nötig.
- Je Ergebnis ein Stempel: Datenrevision, Fingerabdruck `position_cash_types`, Stichtag, Auswahl und Rechenversion
  (Prüfsumme aller Module außer `web/`). Ein abweichender Stempel löst die Gültigkeitsprüfung aus. Kurse und
  Wechselkurse in `market_prices`/`exchange_rates` erhöhen die Datenrevision bereits (geprüft); der Kurscache
  `market_cache.sqlite` nicht – er braucht einen eigenen Stempel, falls die Optimierung dazukommt.
- Gespeichert wird nur, wenn der Stempel nach der Rechnung unverändert ist (wie im vorhandenen Zwischenspeicher).
- Fehlende Werte bleiben unbekannt (`None`), nie 0; die Ablage gibt Ergebnisse unverändert zurück.

### Auslöser

- Nach dem Start: gespeicherte Ergebnisse stehen sofort bereit; veraltete werden neu gerechnet.
- Im Takt (30 s) Stempel prüfen; bei Änderung erst rechnen, wenn 20 s keine weitere Änderung kam (ein Import erhöht die
  Revision oft mehrfach).
- Datumswechsel (neuer Stichtag „heute“) und neue Rechenversion lösen ebenfalls eine Neuberechnung aus.
- Läuft gerade eine Rechnung und ändern sich die Daten, wird sie nicht gespeichert und neu begonnen.

### Anzeige während der Neuberechnung (Nutzerentscheidung 13. Dezember 2026)

Ist das gespeicherte Ergebnis veraltet, zeigt die Ansicht den alten Stand mit deutlichem Hinweis („Stand vom …,
wird neu berechnet“) statt zu warten. Sobald der Hintergrund fertig ist, gilt das neue Ergebnis. Gibt es noch gar kein
gespeichertes Ergebnis, wird wie bisher gerechnet bzw. „wird berechnet“ angezeigt.

### Umfang und Ablage (Nutzerentscheidung 13. Dezember 2026)

- Vorberechnet wird „alle Depots“ und zusätzlich jedes Depot einzeln, jeweils zum Stichtag heute.
- Ablage in einer eigenen Datei `rechenstand.sqlite` neben `v10.sqlite` (abgeleitete Daten, jederzeit löschbar, keine
  Migration der Fachdatenbank, nicht Teil der Sicherung).

### Umsetzung

- `infrastructure/result_store.py`: `ResultStore` (Tabelle `ergebnisse`: Schlüssel, Art, Stempel, Zeitpunkt,
  `vorberechnet`, Ergebnis). Ergebnisse sind die unveränderten Rückgaben des Kerns, abgelegt mit `pickle`; die Datei
  schreibt nur V10 selbst ins Profil, sie darf nicht aus fremder Quelle stammen. Nicht lesbare Einträge gelten als fehlend.
  pickle bleibt (Nutzerentscheidung 13. Dezember 2026): Laden kostet je Ansicht 2–5 ms; eine JSON-Ablage wäre sicher
  gegen fremde Dateien, aber aufwendiger und langsamer. Eine fremde `rechenstand.sqlite` nie ins Profil kopieren;
  Löschen ist immer gefahrlos.
- `ImportWorkflow(result_store=…)`: `get_period_returns`, `get_dashboard_returns`, `get_performance_bridge`,
  `get_fund_costs`, `get_tax_analysis`, `forecast_advance_tax` lesen zuerst die Ablage (gleicher Stempel → sofort) und
  legen frische Ergebnisse ab. Ein veraltetes Ergebnis wird nur gezeigt, wenn es vom Hintergrund gepflegt ist
  (`vorberechnet`), der Hintergrund läuft (`serve_stale_results`, nur im Tray) und es ein äußerer Aufruf ist – nie als
  Baustein einer frischen Rechnung und nie im Vorberechnungslauf.
- Schnittstelle: `get_result_stamp`, `get_precompute_status` (`PrecomputeStatus`), `precompute_views(as_of, should_stop)`
  (`PrecomputeReport`). Der Lauf überspringt schon passende Ergebnisse (nach einem Neustart ohne Änderung wird nichts
  gerechnet), bricht bei Beenden oder Datenänderung ab und räumt danach veraltete bzw. nicht mehr gepflegte Einträge
  (z. B. gestriger Stichtag) auf.
- Hintergrund: Auftrag `rechnen` im Takt nach Ordnerlauf und Kursabruf (erster Lauf nach dem Start ohne Wartezeit,
  sonst 20 s Ruhe nach der letzten Änderung von Stempel oder Stichtag), protokolliert unter „Letzte Läufe“.
- Reihenfolge (21.12.2026): zuerst Depotbestände, Vermögen je Bank und Buchungszahl für „alle Depots“ sowie die
  Bestände je Depot (Dashboard, Bestand, Abgleich), dann Dashboard-Rendite und Analyse aller Depots, Steuern und
  Verlusttöpfe, zuletzt die Analyse je Einzeldepot.
- Seite Dividenden (21.12.2026): das Dividendenraster samt Schätzung des Folgejahres für alle Depots (netto) wird nach
  der Analyse aller Depots mit vorberechnet; Depotfilter und brutto rechnen beim ersten Aufruf. Angekündigte Zahlungen
  holt die Seite vom Datenserver (`/api/v1/dividends/outlook`, nur mit `PORTMAN_V10_DATASERVER_URL`, Zeitgrenze 5 s,
  je Prozess eine Stunde gemerkt); ihr Stand gehört zum Ergebnisschlüssel, ein neuer Abruf erneuert nur die Schätzung.
- Oberfläche: Dashboard und Portfolioanalyse zeigen bei veraltetem Stand den Hinweis `#precompute-stale`
  („… können noch den Stand vom … zeigen …“). Der Renditejob der Seite hält einen alten Stand nicht als fertig fest.
- `start_v10_web.ps1` nutzt die Ablage ebenfalls (passende Ergebnisse überstehen den Neustart), zeigt aber nie einen
  alten Stand.


### Selektive Neuberechnung (22.12.2026)

Die globale Revision löst weiterhin den Hintergrundlauf aus und schützt laufende Berechnungen vor Datenänderungen. Die
Ergebnisablage prüft zusätzlich die protokollierten Änderungen seit dem gespeicherten Stand gegen Typ, Kontenumfang,
Wertpapier und Stichtag einer Ansicht. Bei nachgewiesener Unverändertheit wird nur der Gültigkeitsstempel fortgeschrieben.
Der ursprüngliche Berechnungszeitpunkt bleibt erhalten. Fachliche Ergebnisobjekte werden beim Laden auf die gültige
Datenrevision bezogen. Nicht eindeutig klassifizierte Änderungen, fehlende Revisionen, komplexe Importe und
Rechenversionswechsel führen zur vollständigen Neuberechnung. Wiederverwendete Teilrechnungen bleiben als Cache-Einträge
erhalten. Das Laufprotokoll unterscheidet frisch berechnete von übernommenen Ergebnissen.

Die Vergleichsmessung auf Profil v10.1 umfasst eine einzelne Kursänderung, eine Geldbuchung, EUR/USD, eine
Wertpapiereinlieferung und einen Basiszins. Zusammen sinkt die Laufzeit von 261,50 s auf 121,57 s und die CPU-Zeit
von 299,19 s auf 141,90 s. Alle 127 Ergebnisse je Szenario stimmen mit der vollständigen Neuberechnung überein.
Einzelwerte und Messbedingungen stehen in `docs/TASKS.md`.

### Historische Rechenstände und Laufzeitprotokoll (22.12.2026)

- Die Seite `/neu/hintergrund` zeigt bei jedem neuen Rechenlauf die frisch berechneten Ergebnisse mit Ansicht,
  Depot/Steuerbezug, Stichtag, Variante, Dauer einschließlich Teilrechnungen sowie eigener Rechenzeit. Details werden
  im bestehenden Laufprotokoll dauerhaft bis zur Logrotation gespeichert; für alte Läufe sind keine Einzellaufzeiten bekannt.
- Historische Vorberechnung: alle abgeschlossenen Monatsenden ab dem ersten belegten Geld- oder Depotbestand,
  beginnend mit dem jüngsten fehlenden Monat. Depotbestände (einschließlich historischer, ggf. deaktivierter Depots),
  Vermögen je Bank, Rendite/Kapital, Gewichtung, Performance-Map, Dashboard-Rendite und Fondsgebühren werden archiviert.
  An Dezemberenden kommen die abgeschlossenen Steuerjahre und Verlustverrechnungen hinzu. Zukunftsprognosen
  (Dividenden-Ausblick und Vorabpauschale) werden dabei nicht historisch vorgerechnet.
- Der normale Tageslauf und Ordner-/Kursaufträge haben Vorrang. Pro Leerlauftakt wird maximal ein Monatsende
  verarbeitet; bei Unterbrechung werden bereits gespeicherte Teilergebnisse beim nächsten Versuch übernommen.
  Seit V10-375 ruht die historische Rechnung außerdem bis 30 s nach dem letzten Seitenaufruf; der aktuelle
  Rechenstand rechnet weiter. Historische Vorberechnung lässt sich in den Hintergrund-Einstellungen pausieren und fortsetzen. Ist die Historie
  zum aktuellen Datenstand vollständig, wird der nächste Takt ohne erneute Archivprüfung übersprungen.
- Die Zuordnung archivierter Ergebnisse zu Stichtagen und abgeschlossene Monatsläufe werden in den Tabellen
  `historie_ergebnisse` und `historie` in `rechenstand.sqlite` gespeichert. Nachträglich aufgerufene Ansichten
  abgeschlossener Monate außerhalb eines Monatsendes werden ebenfalls archiviert. Normale Cache-Bereinigung
  löscht keine archivierten Werte. Die bestehende selektive Änderungserkennung prüft auch historische Stände;
  spätere Tageskurse und belegte spätere Vorgänge ändern frühe Stichtage nicht, rückwirkende Änderungen können
  sie erneut vormerken. Bei unklarer Änderung ist die Neuberechnung konservativ. Ist ein archivierter Wert überholt,
  wird er bei direktem Aufruf frisch berechnet.
- Profilprüfung v10.1 (SQLite-Kopie, 419 MiB): 239 abgeschlossene Monatsenden ab 31.01.2007.
  30.11.2026 wurde in 39,57 s vollständig vorbereitet (72 Ergebnisse, 5,3 MiB abgeleitete Cache-Datei);
  Hintergrundseite HTTP 200 mit Laufzeitdetails und Fortschritt. Der erste Monatsendstand 30.11.2026
  wurde danach auch im produktiven, abgeleiteten Rechenstand von v10.1 gespeichert (72 Ergebnisse in 33,5 s).
  Auch 31.10.2026 ist vorbereitet (72 Ergebnisse in 37,3 s). Stand bei Abschluss der Prüfung: 2 von 239 Monaten,
  144 archivierte Ergebnisse. Die übrigen Monatsenden folgen beim Tray-Neustart automatisch nach dem heutigen Rechenstand.
