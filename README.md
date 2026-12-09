# Portman

Depot- und Vermögensverwaltung. Das Repository enthält die bisherige Desktop-Anwendung
(V09) und vier eigenständige Unterprojekte:

| Verzeichnis | Inhalt |
|---|---|
| `src/`, `tests/` | Portman V09, PySide6-Desktopanwendung (Altstand) |
| `portman-parsers/` | Versionierter Parser-Kern für Bank- und Depotbelege |
| `portman-pdf-lab/` | GUI und CLI zum Prüfen und Trainieren der Parser |
| `portman-v10/` | Nachfolger: Fachkern, SQLite-Speicher und Web-Oberfläche |
| `portman-dataserver/` | Lokaler Kurs-, Dividenden- und Factsheet-Server (Docker) |

Jedes Unterprojekt hat eigene Dokumentation und Tests in seinem Verzeichnis. Arbeitsregeln
stehen in `AGENTS.md` (Stamm) und in den `AGENTS.md` der Unterprojekte.

Das Repository enthält keine echten Konto- oder Depotdaten; Datenbanken, Belege, Exporte
und Zugangsdaten bleiben lokal.
