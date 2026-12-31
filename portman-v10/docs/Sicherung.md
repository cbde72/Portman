# Sicherung und Wiederherstellung

Der Anwendungskern stellt `ProfileBackup` in `portman_v10.infrastructure.backup`
bereit. `scripts/profile_backup.py` bietet den Vorgang auch als CLI. Das
Sicherungspaket ist ein neues Verzeichnis und enthält
`portman.sqlite3`, ein Hashmanifest sowie nur die in diesem SQLite-Snapshot
referenzierten Belege und, falls vorhanden, die Einstellungsdateien
`dashboard-konten.json` (Kontenauswahl, Zinssatz und Laufzeit der Cash-Kachel),
`analyse-einstellungen.json` (Zielgewichte, Band, risikofreier Zins, Regeln des Ist-Stands),
`wertpapier-angaben.json` (von Hand eingetragene Sektoren, Branchen, Länder und Größen), `letzte-aenderung.json` (Zeitpunkt der letzten Einstellung), `haushalt.json` (Konten, Kategoriearten und Budgets des Haushaltsbuchs), `optimierung.json` (zuletzt genutzte Eingaben der Portfoliooptimierung)
und `ueberblick.json` (Pauschbetrag, Sparziel).
Sicherungen ohne diese Dateien bleiben wiederherstellbar. Nicht enthalten sind
Rechenstand, Kurscache, Logos, `hintergrund.json` und die Angaben des
Onlineabrufs (`online-*.json`). Eine Sicherung schlägt fehl, wenn ein referenzierter
Beleg fehlt oder sein Inhalt nicht zum Datenbank-Hash passt.

Im Betrieb liegen neben `v10.sqlite` die Dateien `v10.sqlite-wal` und `v10.sqlite-shm` (V10-495). Solange Portman läuft, die
Datenbank deshalb nie als einzelne Datei kopieren: Die letzten Änderungen fehlten. Die Sicherung selbst ist eine einzelne,
vollständige Datei.

```python
from portman_v10.infrastructure.backup import ProfileBackup
from portman_v10.infrastructure.sqlite_store import SQLiteStore

store = SQLiteStore("data/v10.1/v10.sqlite")
bundle = ProfileBackup(store).create("data/backups/portman-2026-11-08")
restored_store = ProfileBackup.restore(bundle, "data/wiederhergestellt")
```

Unter PowerShell aus dem Paketstamm:

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe scripts\profile_backup.py backup --profile .\data\v10.1 --destination .\data\backups\portman-2026-11-08
.\.venv\Scripts\python.exe scripts\profile_backup.py restore --bundle .\data\backups\portman-2026-11-08 --destination-profile .\data\wiederhergestellt
```

Das Werkzeug findet `v10.sqlite` (Web und Tray) oder `portman.sqlite3`; im Paket
heißt die Datenbank immer `portman.sqlite3`, bei der Wiederherstellung bekommt
sie wieder ihren ursprünglichen Namen.

Das Sicherungsziel muss neu sein; das Wiederherstellungsziel muss fehlen oder
leer sein. Eine vorhandene Datenbank wird nicht überschrieben. Die
Wiederherstellung prüft das Format, Pfadbegrenzung, SHA-256-Werte, SQLite
`quick_check` und dass Belegdateien und Datenbank dieselbe Belegliste enthalten.
Das Paket wird als lokaler Verzeichnisbaum abgelegt und ist nicht verschlüsselt.

Gezielte Prüfung aus dem Paketstamm:

```powershell
$env:PYTHONPATH = 'src;tests'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_backup.py' -v
```

Beim Wiederherstellen werden bekannte ältere Schemata auf die aktuelle
Migration gebracht; Sicherungen mit einer neueren, nicht unterstützten
Schemaversion werden abgewiesen. Rückwärtsmigrationen gibt es nicht. Es gibt
noch keinen Bedienfluss in der Oberfläche. Vor einer Nutzerabnahme muss eine
Sicherung in ein getrenntes Profil wiederhergestellt und das Profil dort
praktisch geprüft werden.
