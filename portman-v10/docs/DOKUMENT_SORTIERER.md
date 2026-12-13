# Bankdokumente sortieren

## Ergänzte Erkennung vom 13.12.2026

Der lokale Parser erkennt jetzt weitere Informationsklassen, insbesondere
comdirect-Ausführungsbestätigungen und Fondsfusionen. Diese werden nur zugeordnet;
der Sortierer erzeugt daraus keine Kauf-/Verkaufsbuchung. Das Jahr stammt aus dem
gedruckten Datum, auch bei deutschen Monatsnamen. Ein ausdrücklich gedruckter
Briefmonat mit Jahr kann das Dokumentjahr belegen, ohne einen Tag zu ergänzen.
Die V10-Oberfläche erhält weiterhin alle bankspezifischen Regeln aus dem Parser-Kern.

Zum Prüfen den Sortierer neu starten und „Vorschau erstellen“ wählen. Erwartet für
die zuletzt gemeldete comdirect-Ausführungsbestätigung: Bank **comdirect**, Typ
**Ausführungsbestätigung**, Jahr **2017**. Die beiden Fondsfusionsbelege erhalten
**Fondsfusion / 2020**. PDFs ohne Textebene bleiben manuell zuzuordnen bzw.
benötigen OCR. Die lesende Sichtung und ihre Grenzen sind im
[Parserstatus](../../portman-parsers/docs/PARSERAUFTRAG_STATUS.md) dokumentiert.

Start unter Windows: `start_dokument_sortierer.bat` im V10-Verzeichnis doppelt anklicken.
Die vorhandene V10-Python-Umgebung, Tkinter und das installierte Paket
`portman-parsers` werden verwendet. Die Webanwendung muss dafür nicht laufen.
Nach Parseränderungen das Sortiererfenster vollständig schließen und über dieses
Startskript neu öffnen; eine neue Vorschau im alten Fenster lädt keinen neuen
Parsercode und verwirft nicht alle bereits ermittelten Klassifikationen.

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

**Rechtsklick auf eine Quelldatei → Löschen** verschiebt die ausgewählten
Quelldateien nach `Quellordner/gelöscht`; es erfolgt keine endgültige Löschung.
Mehrere Zeilen mit Strg/Umschalt markieren und eine davon rechts anklicken:
Die Auswahl bleibt erhalten, „Löschen“ verschiebt alle markierten Quellen.
Rechtsklick auf eine nicht markierte Zeile wählt ausschließlich diese Zeile aus.
Auch unbekannte Dokumenttypen können so abgelegt werden.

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

Die Spalte **Dokumenttyp** verwendet für erkannte Einladungen und Mitteilungen
zur Hauptversammlung einheitlich **Hauptversammlung**. Die entsprechenden
Bedingungsdokumente heißen **Vertragsbedingungen** beziehungsweise
**Geschäftsbedingungen**. Diese Zuordnung bleibt auch bei fehlendem Jahr sichtbar.
Die Bezeichnungen werden auch für die Dokumenttypordner neuer Kopien verwendet.

Bei Kostenaufstellungen kann das Ende des strukturiert gelieferten
Kostenberichtszeitraums als Ablagejahr dienen. Dies wird im Hinweis ausdrücklich
als Berichtsjahr gekennzeichnet und ist kein nachgewiesenes Ausstellungsjahr.
Bei Hauptversammlungseinladungen ist ein gelieferter Vorgangstermin der Termin
der Versammlung. Bei Jahressteuerbescheinigungen bleiben Ausstellungsdatum und
Steuerjahr getrennt; nach der bisherigen Priorität wird ein belegtes
Ausstellungsdatum zuerst verwendet. Das gewünschte Ablagejahr kann manuell
korrigiert werden. Der neue comdirect-Bescheinigungshandler ordnet den Beleg zu,
liest aber noch keine Jahressummen oder Steuerbeträge.

Bei Steuerereignissen berücksichtigt der Sortierer auch das strukturierte
Steuerjahr des Parsers. Bei Textwarnungen muss dessen ausdrücklich verknüpfter
Steuerjahresbeleg zuverlässig sein und eindeutig dieses Jahr nennen. Das gilt
auch für Storno-Steuermitteilungen; ihre fachliche Stornowirkung wird dadurch
nicht verändert. comdirect-Kosteninformationen können ein Ausstellungsdatum aus
dem Datum-/Uhrzeitkopf liefern; widersprüchliche Datumsangaben bleiben offen.

Auch ein ausdrücklich zum Steuerereignis gehörender Jahresstand kann das
Steuerjahr bestätigen, wenn er dasselbe Jahr auf einer zuverlässig gelesenen
Fundstelle belegt. FNZ-Kosteninformationen und Erträgnisaufstellungen sowie
ING-Verlustverrechnungs-Zusatzbelege und Baader-Rechnungsabschlüsse können jetzt
inhaltlich zugeordnet werden. Dabei ist das Ablagejahr gegebenenfalls das
Berichts-/Steuerjahr; Datum und Typ werden nicht aus dem Dateinamen abgeleitet.
Diese vier zusätzlichen Informationshandler lesen noch keine Beträge oder
Buchungswirkungen. ING-Hauptversammlungsmitteilungen liefern den Veranstaltungstermin.
Eine tatsächlich unsichere Datumsfundstelle bleibt manuell zu bestätigen, auch
wenn der Parser ein Jahr vorschlägt. Seit Textvorbereitung 7.3.4 erbt eine saubere
Datumszeile keine Glyphenwarnung einer anderen Zeile mehr; die übergeordnete
Seitenwarnung bleibt als Hinweis erhalten. Dies korrigiert unter anderem die
zuvor unnötig offenen Renault-Auszüge.

Wertpapier-Avise zu Übernahme-/Abfindungsangeboten sind Informationsbelege; der
Parser verwendet ihr Kopfdatum und keine Annahmefrist als Dokumentdatum.
Deka-Mitteilungen zu Geschäftsbedingungen können ein ausdrücklich belegtes
Wirksamkeitsdatum liefern. Dessen Jahr wird mit Herkunftshinweis verwendet;
es ist kein nachgewiesenes Ausstellungsjahr. Ertragsthesaurierungen können
ihren Vorgangstag über den verknüpften Zuflussbeleg bestätigen. comdirect-
Verwahrentgeltbelege werden zugeordnet, ohne daraus Gebührenbuchungen abzuleiten.
PDFs ohne auslesbare Textebene bleiben offen; der Hinweis nennt die notwendige
OCR beziehungsweise die manuelle Zuordnung von Bank, Typ und Jahr.

Weitere Informationsbelege sind Renault-Jahressteuerbescheinigungen mit getrenntem
Ausstellungsdatum/Steuerjahr, ING-Bargeld-Aktivierungen, ING-Orderlöschungen und
ING-Entgeltaufstellungen sowie pbb-Anschreiben zur Einlagensicherung. Renault-
Steuerbeträge und ING-Entgeltbeträge werden dabei noch nicht ausgelesen. Eine
Orderlöschung ist keine ausgeführte Wertpapiertransaktion. Deka-Vertragsbedingungen
ohne gedrucktes Datum benötigen weiterhin ein manuell zugeordnetes Ablagejahr.
Zusätzliche PDF-Leerzeichen innerhalb eines numerischen Datums, etwa vor einem
Datumspunkt, werden zugelassen. Das Datum muss weiterhin kalendarisch gültig
sein und bei Textwarnungen auf einer zuverlässig gelesenen Fundstelle beruhen.
Gedruckte FNZ-Depotbestandsübersichten liefern Bank, Typ und Berichtsdatum aus
dem ausdrücklichen Datum-/Uhrzeitkopf. Kursdaten einzelner Wertpapiere werden
nicht als Berichtsdatum verwendet; Bestandswerte werden noch nicht ausgewertet.
Bei jahresübergreifenden Informationsberichten ist das Ende des Zeitraums der
einzelne Berichtsstichtag; der komplette Zeitraum bleibt separat belegt. Ein
beschriftetes comdirect-Dokumentdatum bleibt vom Geschäftstag und von der Valuta
getrennt. Ältere Kosteninformationen mit einfachem Kopfdatum benötigen einen
übereinstimmenden datierten Seitenfuß; widersprüchliche Angaben bleiben offen.

Unbekannte Belegarten, mehrdeutige Zuordnungen, passwortgeschützte PDFs und
Scans ohne lesbare Textebene werden zur Prüfung markiert. Eine allgemeine
Textqualitätswarnung entfernt ein erkanntes Jahr nicht, wenn die konkrete
Dokument-/Berichtsdatumsfundstelle durch eine zuverlässige Seite oder einen vom
Parser als zuverlässig bewerteten Textblock belegt ist. Das gilt auch für
Auszugsstichtage und Vorgangsdaten: Ihre semantisch zugeordnete Fundstelle muss
genau das vom Parser gelieferte Datum enthalten. Ein beliebiges anderes Datum
im selben Jahr genügt nicht. Eine zuverlässige Vorgangsstelle ersetzt kein
unsicheres, vorrangiges Dokumentdatum. Ohne diesen Nachweis bleibt die
Jahreszuordnung bei Textwarnungen manuell zu prüfen; der Hinweis nennt ein
vorhandenes Parser-Vorschlagsjahr. Es ist keine OCR
enthalten. Solche Dokumente lassen sich nach eigener Prüfung manuell zuordnen.

Explizite Parser-Belegreferenzen eines Auszugsstichtags werden ebenfalls
berücksichtigt, etwa wenn der Stichtag mit dem Schlusssaldo belegt ist. Ein
Steuerjahr kann über eine semantische Steuerjahres- oder Jahreszeitraum-Fundstelle
bestätigt werden. Diese muss ausschließlich das gewählte Jahr nennen und
zuverlässig gelesen sein. Eine Erträgnisaufstellung für 2023 wird damit unter
2023 abgelegt, auch wenn sie erst 2024 erstellt wurde. Liefert der Parser bei
einem Dokumenttyp überhaupt kein Datum oder Steuerjahr, bleibt das Ablagejahr
manuell zu ergänzen; ein Datum im Dateinamen wird dafür weiterhin nicht benutzt.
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
