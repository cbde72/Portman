# V10 als Windows-Hintergrundanwendung (Entwurf, 12. Dezember 2026)

Ziel: Portman V10 läuft ohne Konsolenfenster im Hintergrund, die Weboberfläche bleibt unter
`http://127.0.0.1:8765/neu/` erreichbar, und wiederkehrende Abrufe laufen selbsttätig – aber
**nichts wird ohne Prüfung gebucht** (Grundsatz „prüfen vor buchen“).

## Bausteine

| Baustein | Ort | Aufgabe |
|---|---|---|
| Tray-Startpunkt | `src/portman_v10/tray.py`, `start_v10_tray.ps1` | Kompositionswurzel: Store, Workflow, Web-App, Scheduler; waitress auf 127.0.0.1; Tray-Symbol mit „Öffnen“, „Status“, „Neu starten“, „Beenden“ |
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

- `start_v10_tray.ps1` startet `pythonw -m portman_v10.tray` mit dem Profil (Vorgabe wie
  `start_v10_web.ps1`) und kehrt sofort zurück.
- Autostart wird **nicht** automatisch eingetragen. Anleitung: Verknüpfung auf
  `powershell.exe -WindowStyle Hidden -File …\start_v10_tray.ps1` in `shell:startup` ablegen,
  oder `start_v10_tray.ps1 -Autostart` (optional, legt genau diese Verknüpfung an; `-KeinAutostart` entfernt sie).

## Stufen

1. (umgesetzt) Tray, Einzelinstanz, Scheduler mit Kurs- und Ordnerlauf, Anzeige, Platzhalter Online.
2. (umgesetzt) Einstellungen in `/neu/hintergrund` bearbeiten (`save_background_settings`, Revision = Prüfsumme der
   Datei, unbekannte Schlüssel bleiben erhalten); „Ordner jetzt durchsuchen“ / „Kurse jetzt abrufen“
   (`request_background_run`, weckt den Thread, unabhängig vom Intervall); Tray-Benachrichtigung „N neue Belege zu
   prüfen“ nach einem Ordnerlauf mit neuen Belegen.
3. Online-Abgleich an die Bankmodule anbinden (Tresor, SCA durch Nutzer, Ergebnis nur als Vorschau).
