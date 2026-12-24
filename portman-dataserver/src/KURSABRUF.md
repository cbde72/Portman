# Dataserver-Kursabruf

## Automatischer Ablauf

Der Dataserver startet den Kursabruf im Hintergrund, wenn er mit `--auto-fetch` ausgeführt wird. Docker Compose startet ihn mit dieser Option. Die Yahoo-Wertpapiere werden nacheinander abgefragt; zwischen Symbolen wartet der Abruf kurz. Der nächste automatische Lauf beginnt eine Stunde nach dem Ende des vorherigen Laufs.

Gespeichert wird jeweils der tatsächliche Kurs samt ISIN, Symbol, Währung, Kursdatum, UTC-Zeitpunkt und Quelle in `data/yahoo_hourly_quote_history.json`. Neue Beobachtungen werden angehängt. Ein Zeitstempel, der bereits für dieselbe ISIN existiert, wird nicht erneut gespeichert. Der aktuelle Wert bleibt zusätzlich in `data/yahoo_live_quotes.json`, damit ihn bestehende Kursabfragen als `live_quote` liefern können.

Es entstehen keine künstlichen Stundenkerzen. Wenn der Markt geschlossen ist oder Yahoo keinen neuen Kurs liefert, kann der zuletzt gespeicherte Kurs unverändert bleiben. Die angezeigte prozentuale Änderung vergleicht die letzten beiden gespeicherten Beobachtungen.

## Status, Fehler und manueller Abruf

Der letzte Prüfstatus je ISIN wird in `yahoo_hourly_quote_history.json` dokumentiert. Fehler werden beim nächsten stündlichen Lauf erneut versucht. Automatischer und manueller Abruf verwenden dieselbe Sperre; dadurch laufen keine zwei Yahoo-Abrufe gleichzeitig.

Die Kachelansicht ist unter `/kurse` verfügbar. Sie zeigt Kurs, Kurszeit, Währung, prozentuale Änderung, Anzahl gespeicherter Werte, Status, Fortschritt, Erfolgs- und Fehlerzahlen sowie den nächsten Lauf. **Kurse jetzt abrufen** startet denselben Abruf manuell.

Die API stellt die Übersicht über `GET /api/v1/quotes/overview` bereit. Ein manueller Lauf kann mit `POST /api/v1/yahoo/refresh` gestartet werden. Ein zweiter paralleler Start wird mit HTTP 409 abgewiesen. Die API selbst startet beim Lesen keine externen Abrufe.

Kontingente aller Anbieter mit Schlüssel: [ABRUFLIMITS.md](ABRUFLIMITS.md).

## Betrieb

Start und persistente Datenspeicherung sind in [INSTALLATION.md](INSTALLATION.md) beschrieben. Die API-Routen und Antwortfelder stehen in [API.md](API.md). Das Datenverzeichnis muss im Docker-Betrieb persistent eingebunden und für den Container beschreibbar sein.
