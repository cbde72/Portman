# Prüfbericht V10: Fehler und Schwachstellen

Stand: 24. Dezember 2026. Geprüft: Fehlerprotokoll des laufenden Programms, Sicherheitsregeln von Ruff, installierte Pakete gegen die OSV-Datenbank, Schutz der Formulare und Adressen, Datenbankkonsistenz auf einer Kopie. Es war eine gezielte Durchsicht, **keine vollständige Prüfung jeder Codezeile** und keine unabhängige Zweitprüfung.

## Behoben

| Befund | Auswirkung | Aufgabe |
|---|---|---|
| Online-Beträge mit Null am Ende (etwa 1234.50) wurden bei der Übernahme eines Depotbestands abgelehnt | Übernahme brach mit „Unerwarteter Fehler“ ab, am 24. Dezember fünfmal; es wurde nichts Falsches gebucht | V10-369 |
| Wechselkurse einzeln je Kurstag gelesen | „Optimierung“ brauchte viele Sekunden | V10-370 |
| Commit-Anzeige unten auf der Seite blieb nach „Neu starten“ im Tray alt | falsche Versionsangabe | V10-371 |

## Offen

| Rang | Befund | Vorschlag |
|---|---|---|
| Mittel | `pypdf` 6.21.4: präparierte PDFs können sehr viel Speicher belegen (CVE-2026-150312, behoben in 7.2.0). Betrifft das Einlesen fremder PDFs | Aktualisierung als eigener Auftrag, weil der Parser davon abhängt; danach alle Parsertests |
| Mittel | Rund 12 GB alte Datenbankkopien liegen unverschlüsselt im Profilordner (`v10.vor-*.sqlite`) | nach deiner Freigabe ältere Kopien löschen, die letzten behalten; Laufwerkverschlüsselung prüfen |
| Mittel | V10 hat keine Anmeldung. Solange es nur auf dem PC erreichbar ist, ist das vertretbar | nie im Netz freigeben; Weg fürs Handy siehe [Handyzugriff](Handyzugriff.md) |
| Niedrig | `lxml` 6.0.4: Dateizugriff über präpariertes XML (CVE-2026-41066, behoben in 6.1.0). V10 ruft `lxml` nicht selbst auf | bei nächster Gelegenheit aktualisieren |
| Niedrig | `pillow` 13.0.0: Absturz in `ImageMath` (CVE-2026-137940), noch keine Korrektur verfügbar. V10 nutzt die Funktion nicht | beobachten |
| Niedrig | Der Rechenstand wird mit `pickle` gelesen. Eine untergeschobene Datei könnte Code ausführen | Datei `rechenstand.sqlite` nie aus fremder Quelle übernehmen; sie lässt sich jederzeit neu berechnen |
| Niedrig | Verbindung zum Datenserver im Heimnetz unverschlüsselt | im Heimnetz vertretbar; es gehen Kennungen von Wertpapieren hinüber |

## Ohne Befund

- Änderungen sind durch Formularschutz und Herkunftsprüfung gesichert, fremde Rechnernamen werden abgelehnt.
- Das Programm lauscht nur auf dem eigenen PC; Skripte laufen nur mit Einmalkennung.
- Datenbankabfragen: In den durchgesehenen Stellen stammen eingesetzte Tabellen- und Feldnamen aus dem Programm, Werte werden getrennt übergeben.
- Bankzugänge liegen im Anmeldetresor von Windows; im Quelltext fanden sich keine Schlüssel oder Kennwörter.
- Datenbankkopie: Prüfung „ok“, keine verletzten Verknüpfungen, Bestandsindex auf aktueller Revision.
- Die übrigen fünf Fehlerarten im Protokoll seit dem 17. Dezember traten zuletzt vor dem heutigen Neustart um 12:32 Uhr auf, danach nicht mehr.
