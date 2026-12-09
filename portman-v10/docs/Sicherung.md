# Sicherung und Wiederherstellung

Der Anwendungskern stellt `ProfileBackup` in `portman_v10.infrastructure.backup`
bereit. `scripts/profile_backup.py` bietet den Vorgang auch als CLI. Das
Sicherungspaket ist ein neues Verzeichnis und enthält
`portman.sqlite3`, ein Hashmanifest sowie nur die in diesem SQLite-Snapshot
referenzierten Belege. Eine Sicherung schlägt fehl, wenn ein referenzierter
Beleg fehlt oder sein Inhalt nicht zum Datenbank-Hash passt.

```python
from portman_v10.infrastructure.backup import ProfileBackup
from portman_v10.infrastructure.sqlite_store import SQLiteStore

store = SQLiteStore("data/portman.sqlite3")
bundle = ProfileBackup(store).create("backups/portman-2026-11-08")
restored_store = ProfileBackup.restore(bundle, "data-restored")
```

Unter PowerShell aus dem Paketstamm:

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe scripts\profile_backup.py backup --profile .\data --destination .\backups\portman-2026-11-08
.\.venv\Scripts\python.exe scripts\profile_backup.py restore --bundle .\backups\portman-2026-11-08 --destination-profile .\data-restored
```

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
