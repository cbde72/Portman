# Portman V10 – Claude Code

@AGENTS.md

## GUI-Auftrag: Konten & Depots

**Status 12. November 2026:** Dieser GUI-Auftrag ist umgesetzt (Kontenliste und
-maske in `web/accounts.py`, Tests `tests/test_web_accounts.py`); Browser-Nutzerprüfung
steht aus. Der Schreibbereich unten gilt nur für GUI-Folgeaufträge. Aktueller Stand und
nächste Schritte stehen in `docs/TASKS.md` (Fahrplan Abschluss comdirect-Import).

Arbeite im vorhandenen PortmanV10-Worktree auf dem Branch
`codex/portman-v10-foundation`. Verwende diesen Branch und Worktree
für den gesamten Auftrag. Prüfe vor Beginn Branch, Startcommit und
Git-Status.

Der nachfolgende Schreibbereich gilt für diesen GUI-Auftrag.
Erhalte vorhandene Änderungen und stage ausschließlich die eigenen
GUI-Dateien. Arbeite im selben Worktree zeitlich getrennt von anderen
Agenten, damit Änderungen eindeutig zugeordnet bleiben.
### Erlaubter Schreibbereich

Pfade relativ zum Repository-Root:

- `portman-v10/src/portman_v10/web/**`
- `portman-v10/tests/test_web_*.py`

Andere Dateien dürfen als Referenz gelesen werden. Falls eine Änderung
an Anwendungsschnittstelle, SQLiteStore, Parser oder Migrationen nötig
ist, nenne die Datei und den Grund. Setze die übrige GUI-Arbeit fort.

### Umsetzung

- Ergänze in der vorhandenen Web-GUI eine Liste und eine Eingabemaske
  für Girokonto, Verrechnungskonto und Depot.
- Verwende `AccountInput` und `AccountIdentifier` aus
  `src/portman_v10/application/contracts.py` sowie die vorhandenen
  Methoden `list_accounts()`, `get_account()` und `save_account()`.
  Die Regeln für Revisionen und Kennungen stehen in `docs/Schnittstelle.md`.
- Für Geldkonten Name, Bank, Typ, Währung und IBAN erfassen. Für Depots
  Name, Bank, Depotnummer und Referenzkonto erfassen. Ein Girokonto
  kann Referenzkonto sein.
- Kontenpflege und Import verwenden dasselbe Web-Testprofil.
  Standard ist `data/web-test/v10.sqlite`. Wenn der Webserver mit
  `PORTMAN_V10_WEB_DATA` gestartet wurde, gilt dieses Profilverzeichnis.
- Beim Bearbeiten die erwartete Revision und alle beizubehaltenden
  Kennungen übergeben. Die HTML-Vorlagen zeigen Daten und erfassen
  Eingaben. Validierung und Speicherung laufen über die vorhandene
  Anwendungslogik. Den bestehenden Formularschutz weiterverwenden.

### Abnahme

1. Geldkonto und Depot im Web-Testprofil anlegen und verknüpfen.
2. Seite neu laden und prüfen, ob beide Einträge erhalten sind.
3. Einen comdirect-Kaufbeleg erneut zur Vorschau einreichen.
   Eindeutige IBAN und Depotnummer sollen automatisch zugeordnet werden.
4. Relevante Webtests, Ruff und `git diff --check` ausführen.
5. Den Diff zum Startcommit sowie gestagte, ungestagte und neue Dateien
   gegen den Schreibbereich prüfen. Fremde Änderungen erhalten.
6. Geänderte Dateien, Testergebnisse und einen kurzen Browser-Prüfablauf
   nennen. Push und Merge erfolgen auf gesonderten Auftrag.

Die gemeinsame AGENTS.md im selben Verzeichnis ist die verbindliche Projektgrundlage. Keine Kopie ihrer Architektur- und Datenregeln hier pflegen. Falls der Import nicht aufgelöst werden kann, AGENTS.md ausdrücklich lesen, bevor Dateien geändert werden.

## Rolle
- Standard: Nur den konkret beauftragten Arbeitsschritt umsetzen und passend testen.
- Bei Review-Auftrag: zunächst nur lesen und prüfen, keine Dateien ändern. Relevante Spezifikation, Diff und Tests prüfen; Befunde mit Datei/Zeile, Auswirkung und gezieltem Korrekturvorschlag nennen.
- Keine weiteren Agenten ohne ausdrücklichen Auftrag starten.
- Keine gleichzeitigen Schreibänderungen im Worktree eines anderen Agenten.

## Arbeitsweise
- Auf Deutsch und knapp kommunizieren. Bereits geklärte Architektur nicht erneut diskutieren.
- Projektkontext gezielt laden; vollständigen Bauplan nur lesen, wenn die Aufgabe ihn tatsächlich benötigt.
- Technische Isolation nicht aus dieser Datei ableiten; Berechtigungen der Umgebung gelten unabhängig.
- Abschluss: umgesetzt/geprüft, ausgeführte Tests und verbleibende Einschränkungen. Nicht ausgeführte Prüfungen ausdrücklich benennen.
