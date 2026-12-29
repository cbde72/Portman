# Portman

Depot- und Vermögensverwaltung. Das Repository besteht aus vier eigenständigen Unterprojekten:

| Verzeichnis | Inhalt |
|---|---|
| `portman-parsers/` | Versionierter Parser-Kern für Bank- und Depotbelege |
| `portman-pdf-lab/` | GUI und CLI zum Prüfen und Trainieren der Parser |
| `portman-v10/` | Portman: Fachkern, SQLite-Speicher und Web-Oberfläche |
| `portman-dataserver/` | Lokaler Kurs-, Dividenden- und Factsheet-Server (Docker) |

Jedes Unterprojekt hat eigene Dokumentation und Tests in seinem Verzeichnis; `docs/` im Stamm
enthält übergreifende Berichte (u. a. PDF Lab, Audits). Arbeitsregeln
stehen in `AGENTS.md` (Stamm) und in den `AGENTS.md` der Unterprojekte.

Das Repository enthält keine echten Konto- oder Depotdaten; Datenbanken, Belege, Exporte
und Zugangsdaten bleiben lokal.
