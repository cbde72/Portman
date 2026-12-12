# Bankdokumente sortieren

Start unter Windows: `start_dokument_sortierer.bat` im V10-Verzeichnis doppelt anklicken.
Die vorhandene V10-Python-Umgebung, Tkinter und das installierte Paket
`portman-parsers` werden verwendet. Die Webanwendung muss dafür nicht laufen.

## Bedienung

1. Quellordner auswählen. Vorgabe ist `Desktop/history` im eigenen Benutzerprofil,
   bei Chris also `C:\Users\chris\Desktop\history`.
2. Zielbasis auswählen. Vorgabe ist derselbe Ordner. Darunter wird beim Kopieren
   `Bankdokumente/Bank/Dokumenttyp/Dokumentjahr` angelegt.
3. **Vorschau erstellen** liest PDFs einschließlich Unterordnern. Das Zielarchiv
   sowie `dublikate`, `gelöscht` und verknüpfte Dateien/Verzeichnisse werden ausgelassen.
4. Bank, Dokumenttyp, Jahr und Hinweise prüfen. Orange Zeilen brauchen eine
   manuelle Zuordnung. Dafür eine oder mehrere Zeilen mit Strg/Umschalt auswählen,
   die drei Felder ausfüllen und **Für Auswahl übernehmen** drücken.
5. **Alle erkannten kopieren** verarbeitet vollständige, noch nicht kopierte
   Zuordnungen. **Auswahl kopieren** verarbeitet nur die ausgewählten Zeilen;
   deren Zuordnung muss vollständig sein.

Beispiel:

```text
history/
  Originalbeleg.pdf
  Bankdokumente/
    comdirect/
      Finanzreport/
        2025/
          Originalbeleg.pdf
```

## Duplikate und Rechtsklick-Menü

Die Spalte **Duplikat** unterscheidet `Nein`, `Ja – weitere Quelle` und
`Ja – im Archiv`. Maßgeblich ist exakt gleicher Dateiinhalt (SHA-256), nicht der
Dateiname. Von mehreren gleichen Quelldateien bleibt zunächst die erste als
Original erhalten. Beim erneuten Einlesen werden bereits kopierte Quelldateien
ignoriert und nicht in die Vorschau aufgenommen. Direkt nach einer Kopieraktion
können die noch angezeigten Zeilen als Archiv-Duplikate markiert sein; beim
nächsten Scan entfallen auch diese Zeilen.

**Duplikate verschieben** verschiebt alle aktuell bestätigten Duplikate nach
`Quellordner/dublikate`. Der ursprüngliche relative Unterordner bleibt erhalten.
Vor jedem Verschieben werden Quelldatei und verbleibende Referenz erneut gelesen
und verglichen. Eine unveränderte zweite Kopie muss außerhalb von `dublikate`
und `gelöscht` erhalten bleiben. Andernfalls bleibt die Quelldatei an ihrem Platz
und die Zeile meldet den Fehler. Nach „Alle erkannten kopieren“ kann auch das
Original ein Duplikat der geprüften Archivkopie sein.

**Rechtsklick auf eine Quelldatei → Löschen** verschiebt nur die angeklickte
Datei nach `Quellordner/gelöscht`; es erfolgt keine endgültige Löschung. Auch
unbekannte Dokumenttypen können so abgelegt werden. Eine vorherige Mehrfachauswahl
führt bei diesem Menüpunkt nicht zum Verschieben weiterer Zeilen.

**Rechtsklick → Zeile kopieren** kopiert die vollständige angeklickte Tabellenzeile
mit allen sichtbaren Spaltenwerten als tabulatorgetrennten Text in die Zwischenablage.
Damit lassen sich die Werte beispielsweise in eine Tabelle einfügen. Die PDF-Datei
bleibt dabei unverändert.

Beide Verschiebeaktionen erhalten vorhandene Zieldateien und vergeben bei
Namenskonflikten eine zusätzliche Nummer. Die Quellstelle entfällt erst nach dem
Verschieben beziehungsweise einer geprüften Kopie bei einem Dateisystemwechsel.
Die Ordner `dublikate` und `gelöscht` werden bei jedem Scan einschließlich
Unterordnern ausgeschlossen - auch nach einem Programmneustart. Zurückholen ist
über den Windows-Explorer möglich; die Anwendung leert diese Ordner nicht.

## Einstellungen speichern und laden

Quellordner, Zielbasis und die Option „Auch Unterordner lesen“ werden automatisch
nach einer Änderung und beim Schließen gespeichert. Beim nächsten Programmstart
stehen die zuletzt verwendeten Werte wieder in den Feldern. Die Zielbasis ist
der übergeordnete Ordner; `Bankdokumente` wird weiterhin darunter angelegt.

Die Einstellungen liegen benutzerbezogen unter
`%LOCALAPPDATA%/Portman/DokumentSortierer/einstellungen.json`, unabhängig vom
Quell- und Zielverzeichnis. Darin stehen nur die drei Einstellungen, keine
PDF-Inhalte oder Zugangsdaten. Die Datei wird atomar ersetzt. Beschädigte oder
nicht lesbare Einstellungen führen zu Standardwerten und einer Statusmeldung;
Speicherfehler werden angezeigt. Eine neue Vorschau oder Kopieraktion wird beim
Programmstart nicht automatisch ausgeführt.

## Erkennung und Grenzen

Bank und Dokumenttyp stammen aus der bestehenden Portman-Parsererkennung des
PDF-Inhalts. Das Jahr stammt bevorzugt aus dem Dokument-/Berichtsdatum, danach
aus Stichtagen, dem Steuerjahr oder eindeutigen Vorgangsdaten des Parsers. Die
Herkunft wird beim Auswählen angezeigt. Steuerjahr und Vorgangsjahr können vom
Ausstellungsjahr abweichen; dann das gewünschte Ablagejahr korrigieren.
Mehrere widersprüchliche Jahre bleiben offen. Dateinamen und Datei-Zeitstempel
werden nicht für die automatische Zuordnung benutzt.

Unbekannte Belegarten, mehrdeutige Zuordnungen, passwortgeschützte PDFs und
Scans ohne lesbare Textebene werden zur Prüfung markiert. Eine allgemeine
Textqualitätswarnung entfernt ein erkanntes Jahr nicht, wenn die konkrete
Dokument-/Berichtsdatumsfundstelle durch eine zuverlässige Seite oder einen vom
Parser als zuverlässig bewerteten Textblock belegt ist. Ohne diesen Nachweis
bleibt die Jahreszuordnung bei Textwarnungen manuell zu prüfen. Es ist keine OCR
enthalten. Solche Dokumente lassen sich nach eigener Prüfung manuell zuordnen.
**PDF öffnen** öffnet die Originaldatei im installierten PDF-Programm.

## Dateischutz

- Vorschau und Kopieren verändern Originale nicht. Nur die ausdrücklich gewählten
  Aktionen „Duplikate verschieben“ und Rechtsklick „Löschen“ verschieben Quelldateien
  in die dafür genannten Ordner. Es gibt keine endgültige Löschung.
- Vorhandene Zieldateien werden niemals überschrieben oder gelöscht.
- Gleicher Inhalt im selben Bank-/Typ-/Jahresordner wird anhand SHA-256 erkannt,
  auch bei anderem Dateinamen. Die vorhandene Kopie bleibt unverändert.
- Gleicher Name mit anderem Inhalt ergibt beispielsweise `Beleg (2).pdf`.
- Vor dem Kopieren wird geprüft, ob die Quelle seit der Vorschau verändert wurde;
  anschließend wird der Inhalt der neuen Kopie geprüft.
- Bei Abbruch oder Schreibfehler wird ausschließlich die gerade neu erstellte
  unvollständige Kopie entfernt. Abgeschlossene Kopien bleiben erhalten.
- Keine Kontodatenbank wird geöffnet oder verändert. PDF-Inhalte werden lokal
  verarbeitet; es gibt keinen Upload. PDF-Texte werden nicht gespeichert. Das
  getrennte Kopierprotokoll enthält ausschließlich Inhaltskennungen und relative Zielpfade.

## Bereits kopierte Dateien beim nächsten Start

Erfolgreiche Kopien werden im Zielarchiv in `.portman-sortierer.sqlite` vermerkt.
Beim nächsten Einlesen - auch nach einem Programmneustart - werden Originale mit
bereits vorhandener, inhaltsgleicher Zielkopie vor der PDF-Analyse übersprungen.
Der Status zählt die ignorierten Dateien. In der Vorschau stehen nur noch zu
bearbeitende PDFs und deren Quell-Duplikate. Bereits abgelegte Originale werden
nicht erneut analysiert und erscheinen auch nach einem Neustart nicht mehr in
der Liste, solange ihre Zielkopie vorhanden und inhaltsgleich ist.

Die Prüfung verwendet den Dateiinhalt und kontrolliert die Zielkopie erneut.
Ein geänderter Dateiname verhindert das Überspringen nicht. Fehlt die Kopie oder
ist ihr Inhalt verändert, erscheint das Original erneut zur Bearbeitung. Kopien
aus älteren Programmversionen ohne Protokoll werden ebenfalls durch einen
Inhaltsabgleich des Archivs erkannt. Die Vorschau bleibt lesend; Protokolleinträge
werden erst nach erfolgreicher Kopie beziehungsweise Prüfung einer vorhandenen
identischen Kopie gespeichert. Das Protokoll gehört zum jeweiligen Zielarchiv.

## Geschwindigkeit

Größere Stapel mit mindestens 64 unterschiedlichen neuen PDF-Inhalten werden mit
bis zu vier getrennten Leseprozessen verarbeitet. Kleine Stapel bleiben seriell,
um Prozessstartkosten zu vermeiden. Gleiche Inhalte werden je Programmlauf nur
einmal analysiert. Das Kopierprotokoll wird je Scan einmal geladen. Prüfsummen
werden im laufenden Scan wiederverwendet, solange Dateigröße, Zeitstempel und
Dateiidentität unverändert sind; ein neuer Scan erneuert die Inhaltsprüfungen.
Vor Kopieren oder Verschieben wird die Quelle erneut geprüft. Bei Abbruch können
die gerade laufenden PDF-Lesevorgänge noch sauber zu Ende laufen.

## Prüfung

Aus dem V10-Verzeichnis in PowerShell:

```powershell
$env:PYTHONPATH = 'src;tests'
.venv\Scripts\python.exe -m unittest test_document_sorter test_document_sorter_journal test_document_sorter_performance test_document_sorter_moves test_document_sorter_settings test_document_sorter_gui -v
```

Die Tests verwenden ausschließlich temporäre synthetische Dateien. Der native
Symlink-Test kann ohne Windows-Entwicklermodus beziehungsweise passende Rechte
übersprungen werden; die Ablehnung erkannter Zielverknüpfungen wird separat geprüft.
