# AGENTS.md

## Aktives Projekt

Das aktive Projekt ist dieses Repository (`Portman`). Änderungen, Starts und
Tests hier ausführen. Antworten auf Deutsch.

Aktive Entwicklung findet in **`portman-v10/`** statt; V09 ist Altstand und wird
nur noch auf ausdrücklichen Auftrag geändert. Jedes Unterprojekt hat eine
eigene `.venv`, eigene Tests und gegebenenfalls eine eigene `AGENTS.md`, die für
Arbeiten in diesem Verzeichnis zusätzlich gilt und Vorrang hat.

## Repo-Struktur (fünf eigenständige Unterprojekte)

| Verzeichnis | Inhalt |
|---|---|
| `portman-v10/` | Nachfolger: Fachkern (domain/application/infrastructure), SQLite-Speicher, Flask-Weboberfläche |
| `portman-v09/` | Bisherige PySide6-Desktopanwendung (Altstand) |
| `portman-parsers/` | Versionierter Parser-Kern für Bank- und Depotbelege |
| `portman-pdf-lab/` | GUI + CLI zum Prüfen und Trainieren der Parser |
| `portman-dataserver/` | Lokaler Kurs-, Dividenden- und Factsheet-Server (Docker) |

`docs/` im Stamm enthält übergreifende Berichte und Audits (überwiegend V09/Importer).

- **`portman-v10/`** — eigene Regeln in `portman-v10/AGENTS.md` (Architektur,
  Datenregeln, Prüfung) und `portman-v10/CLAUDE.md`; Aufgaben in
  `portman-v10/docs/TASKS.md`.
  - Code in `portman-v10/src/portman_v10/` (`domain`, `application`,
    `infrastructure`, `web`); Oberflächen nutzen nur die Anwendungsschnittstelle
    (`application/contracts.py`), keine eigenen Finanzrechnungen.
  - Weboberfläche: `start_v10_web.ps1` startet `http://127.0.0.1:8765`; neue
    Oberfläche unter `/neu/`. Profil `data/web-test/v10.sqlite` (oder
    `PORTMAN_V10_WEB_DATA`).
  - Nutzt `portman-parsers` als installiertes Paket (Pin in
    `requirements-parser.txt`); keine Abhängigkeit auf V09 oder PDF Lab.
- **`portman-v09/`** — Einstiegspunkt `portman-v09/src/Gui/PortMan_V09.py`
  (kein `python -m`-Modul). Pakete in `portman-v09/src/`: `portman/` (GUI +
  Fachlogik), `portfolio_v5/` (Modelle/Speicher), `Gui/`. Start per
  `portman-v09/start_v09.bat` → legt `portman-v09/.venv` an
  (`--system-site-packages`), `tools/prepare_environment.py` installiert
  `requirements.txt` und prüft `fints==5.0.0` (exakt).
- **`portman-parsers/`** — unabhängiger Parser-Kern (DTOs, Plugin-Auswahl,
  Validierung). Keine Abhängigkeit auf V09, V10, GUI, OCR oder Persistenz.
  Änderungen dort sind ein eigener Auftrag.
- **`portman-pdf-lab/`** — eigenständige GUI + CLI für `portman-parsers`
  (PySide6). CLI: `python -m portman_pdf_lab gui`, `batch ORDNER --csv …`;
  `batch` exportiert optional lesend Trainingsdaten per `--training-database`.
  `portman-pdf-lab/build/` ist ein veraltetes, nicht versioniertes Build-Artefakt.
- **`portman-dataserver/`** — Docker-Dienst in `portman-dataserver/src/`
  (`server.py`, Abruf-Scheduler je Quelle, `compose.yaml`); Auftrag in
  `portman-dataserver/TASK.md`, Quellen- und Betriebsdoku als `*.md` in `src/`.
  Zugangsschlüssel nur in `.env` (Vorlage `.env.example`), nie committen.

## Tests (getrennte Suiten je Unterprojekt)

Jeweils aus dem Unterprojektverzeichnis mit dessen `.venv` ausführen:

- **V10:** `unittest`, `src` und `tests` auf dem PYTHONPATH:
  `PYTHONPATH="src;tests" .venv/Scripts/python.exe -m unittest discover -s tests`
  (Gesamtsuite ca. 10–12 Minuten; gezielt `-m unittest tests.test_…`).
- **V09:** `pytest` (`portman-v09/pytest.ini`: `pythonpath = src`,
  `testpaths = tests`) → aus `portman-v09/` `python -m pytest tests/…`.
- **`portman-parsers/`** und **`portman-pdf-lab/`**: `pytest` über die eigene
  `pyproject.toml` (`testpaths = ["tests"]`).

### Windows: pytest-Basetemp ist gesperrt

Der Default-Basetemp `C:\Users\<user>\AppData\Local\Temp\pytest-of-<user>` ist
hier gesperrt und löst `PermissionError: [WinError 5]` aus. pytest immer mit
eigenem Basetemp laufen lassen:

```powershell
python -m pytest tests/test_foo.py -p no:cacheprovider --basetemp="C:\Users\chris\AppData\Local\Temp\opencode\pt"
```

(alternativ beliebiges schreibbares Verzeichnis; ohne `--basetemp` schlagen
Setup/Teardown vieler Tests fehl).

## Lint

`ruff` über die `pyproject.toml` des Unterprojekts (V09 und V10:
`target-version = "py313"`, `line-length = 160`, nur Regel `F`/pyflakes).
Aus dem Unterprojekt: `python -m ruff check src tests`.

## Datenschutz (wichtig, Repo ist öffentlich)

- Laufzeitdaten (`data/`, `logs/`, `history/`, `factsheets/`) sind in allen
  Unterprojekten gitignoriert: echte Portfolios, SQLite, Belege, Backups, Sessions.
- `*.portman.json`-Exporte und `portman-dataserver/export/` (Depotexporte)
  enthalten echte Namen/Kontonummern bzw. Bestände → niemals committen.
- Tests und Tools dürfen keine echten Kontodaten in `test_reports/` schreiben.
- Keine echten Datenbanken, PDFs, Zugangsdaten oder API-Schlüssel committen.

## Konventionen / Fallstricke

- Code, Kommentare und UI-Texte sind Deutsch; auch Meldungen an Nutzer Deutsch.
- SQL-Migrationen immer mit LF-Zeilenenden (V10 prüft SHA-256 der Rohbytes).
- V09: Repository-Zugriff über `RepositoryV09` (bzw. `PortfolioRepository` in
  `portfolio_v5`); Import-/Chart-Logik ist stark modular (`chart_*.py`,
  `import_v09.py`), Änderungen dort über die gezielten Tests absichern;
  `custom_charts.json` liegt neben der Datenbank (`chart_config.py`).
- Scratch, nicht als Quellcode behandeln: `.continue/`, `pytest-*.txt`, `tmp/`,
  `p.out`, `tools/*.pdf|*.zip`, `*.tar`/`*.tar.gz`-Abbilder im Datenserver.
