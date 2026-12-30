# Online-Kontoanbindung in V10

Stand: 13.12.2026, lokaler uncommitteter Arbeitsstand auf Basis von `6cb7f08`.
Die neue Oberfläche liegt unter `/neu/onlineabruf`.

## Bedienung

1. V10-Webserver nach dem Update neu starten: `./start_v10_web.ps1` im
   V10-Verzeichnis. Ein eigenes Testprofil verwenden, bevor echte Daten übernommen werden.
2. Unter „Onlineabruf“ ING, Baader / ZERO, comdirect, Renault Bank direkt,
   Miles & More oder FNZ Bank auswählen. FinTS benötigt Zugangsnummer, PIN und Produkt-ID; comdirect
   zusätzlich seine API-Clientdaten. Zugangsdaten lassen sich für das aktuelle
   V10-Profil im Windows-Anmeldeinformationsspeicher speichern.
3. Abrufen; das Startdatum wählt V10 je Konto, ein eigener Zeitraum ist möglich. Ohne Startdatum wird keine Umsatzhistorie
   geladen. „Alle gespeicherten Banken synchronisieren“ fragt die gespeicherten
   Zugänge nacheinander ab. Fehler einer einzelnen Bank verhindern die übrigen
   Abrufe nicht. TAN-Anfragen und Fortschritt erscheinen oben; Abbrechen wird
   bis zum Adapter weitergegeben. Eine bereits laufende HTTP-Antwort kann noch
   bis zu ihrem Transporttimeout dauern.
4. Umsätze durchsuchen und mit Zurück/Weiter vollständig prüfen. Pro Seite
   werden 100 Zeilen geliefert; es gibt keine Abschneidung nach 250 Umsätzen.
5. Für jede gewünschte Bankquelle ein vorhandenes V10-Geldkonto oder Depot
   auswählen. Neue Konten zuerst in der Kontenpflege anlegen. Nicht ausgewählte
   Quellen bleiben außerhalb des Imports. Die bestätigte Zielauswahl wird im
   Profil gespeichert und beim nächsten Abruf vorgeschlagen.
6. Eindeutige gespeicherte Zuordnungen werden nach dem Abruf automatisch verwendet.
   Bei neuen Zuordnungen löst „Eindeutige Buchungen übernehmen“ die Übernahme aus.
   Der vorhandene Importkern übernimmt vollständige, eindeutige Online-Kandidaten,
   überspringt sichere Dubletten und legt die verbleibenden Prüffälle atomar in
   einer separaten Importvorschau ab. Die Zusammenfassung nennt Buchungen,
   Dubletten, Depotbestände und offene Vorgänge. Rücknahme, Revisionsprüfung und
   Originalbelege bleiben erhalten. Wiederholtes Absenden desselben Abrufs öffnet
   das vorhandene Ergebnis.

## Vorrang der PDF-Quelle

**PDF ist die Hauptimportquelle. Online-Umsätze sind vorläufige Ergänzungen.**

- Ein zu einer vorhandenen PDF-Buchung eindeutig passender Online-Umsatz wird
  als Information übersprungen. Die PDF-Buchung und ihre Metadaten bleiben
  unverändert. Online-Ergänzungen an PDF-Buchungen sind auch im Commit gesperrt.
- Kommt der PDF-Finanzreport später, wird seine passende Buchung mit dem
  Online-Vorgang verbunden. Es entsteht keine zweite Geldposition. Der PDF-Beleg
  wird zur primären Quelle; seine Angaben zu Empfänger, Verwendungszweck, belegter Valuta und
  Originaltext lösen die vorläufigen Online-Angaben ab. Unabhängige manuelle
  Feldänderungen bleiben erhalten.
- Die Zuordnung verlangt passendes Konto, Währung, Betrag und Buchungstag.
  Mehrere Treffer, abweichende Beträge oder widersprüchliche Referenzen bleiben
  prüfpflichtig; es wird kein beliebiger Online-Vorgang gelöscht oder ersetzt.
- Die Online-Herkunft bleibt nachvollziehbar. Rücknahme nur des Online-Imports
  lässt die vom PDF getragene Buchung bestehen. Rücknahme des PDF-Imports stellt
  die noch aktive Online-Quelle wieder her, sofern das betreffende Feld nicht
  unabhängig geändert wurde. Beide Quellen zusammen lassen sich ebenfalls über
  die normale Import-Rücknahme behandeln.

Salden sind Vergleichsinformationen und erzeugen keine künstlichen
Korrekturbuchungen. Depotbestände sind gesonderte Stichtagsberichte. Vollständige, eindeutig zugeordnete Berichte ohne Konflikt am selben Stichtag werden automatisch übernommen; sonst ist eine ausdrückliche Prüfung erforderlich. Sie erzeugen keine geschätzten Käufe. Ein von der
Bank ausdrücklich vollständig bestätigtes leeres Depot ist ein gültiger Bericht.

## Bankabhängige Zugangsdaten und Kontozuordnungen (23.12.2026)

Die Auswahl einer Bank lädt ausschließlich die Metadaten ihres profilspezifischen Windows-Zugangs.
PIN und Client-Secret bleiben verdeckt und werden nur bei ausdrücklich gewähltem Laden
oder beim Bankabruf verwendet. Ein Bankwechsel leert alle Eingabefelder und verwirft
verspätete Antworten der vorherigen Auswahl. Explizites Speichern und Löschen stehen ohne
Banklogin zur Verfügung; die optionale Speicherung beim Abruf erfolgt erst nach einem erfolgreichen
Abruf. Eine abgelehnte Anmeldung überschreibt keinen vorhandenen Zugang.

Eigene IBAN, Konto- und Depotnummer werden aus den Bankantworten übernommen. Nur ein eindeutiger
Treffer in aktiven, kompatiblen Portman-Konten wird vorausgewählt. Widersprüche oder mehrere
mögliche Treffer bleiben offen. Bestätigte Zuordnungen und ausdrückliche Abwahlen werden atomar
in der Profildatei als Bankquellen-Hash und Konto-ID gespeichert; beim nächsten Abruf werden sie
erneut geprüft. Neu automatisch erkannte Zuordnungen müssen beim ersten Mal bestätigt werden.

Profilkopie geprüft: 18 von 18 vorhandenen relevanten Konto-/Depotkennungen eindeutig erkannt;
Kontozuordnungen nach Workflow-Neustart wieder geladen. Nativer Windows-Anmeldedatenspeicher mit
vier synthetischen, isolierten Testzugängen erfolgreich gespeichert und geladen; Testzugänge entfernt.
Keine echten Zugangsdaten geändert.

## Miles & More Kreditkarte (V10-457, 29.12.2026)

Die Karte wird über FinTS der Deutschen Bank abgefragt (Segment `HKKKU`). Benötigt werden Zugangsnummer, PIN, Produkt-ID
und der Gerätename der Bank-App, genau wie er dort steht. Freigegeben wird in der App, höchstens drei Minuten lang, bei
Bedarf für Anmeldung und Umsätze getrennt.

- Übernommen werden gebuchte Umsätze und der Saldo zum Vergleich; vorgemerkte Umsätze werden nur gezählt.
- Die Bank hält 775 Tage vor; ein früherer Beginn wird darauf begrenzt.
- Die Kartennummer verlässt den Bankadapter nur mit den letzten vier Ziffern. Danach wird das Portman-Konto erkannt, wenn
  dort die Kartennummer als Kennung hinterlegt ist.
- PDF-Abrechnungen bleiben führend. Eine Zahlung, die der Kartenausgleich schon vom Girokonto gebucht hat, wird übersprungen.
- Zwei gleich hohe Umsätze eines Tages bleiben zur Prüfung offen.

## FNZ Bank / finvesto (V10-458, 29.12.2026)

Die FNZ Bank bietet weder FinTS noch eine veröffentlichte Schnittstelle. Portman nutzt die Leseabfragen des Kundenportals
`portal.fnz.de`. **Das kann gegen die Nutzungsbedingungen der Bank verstoßen; ob der Abruf genutzt wird, entscheidet der
Nutzer.** Ändert die Bank ihr Portal, bricht der Abruf mit einer Meldung ab.

- Zugang: Zugangsnummer und PIN des Portals, keine Produkt-ID. Die Anmeldung wird einmal gesendet und in der
  FNZsecure-App freigegeben (höchstens drei Minuten). Alle Anfragen gehen nur an `https://portal.fnz.de`; Sitzung und
  Cookies werden nicht gespeichert.
- Fondsdepots: Stückzahl und Wert je ISIN zum Abruftag. Die Summe muss zum Depotwert der Übersicht passen, sonst wird
  nichts übernommen. Einstandswerte liefert das Portal nicht.
- Konten: gebuchte Umsätze und Saldo; offene Aufträge werden nur gezählt.
- Käufe, Verkäufe und Wiederanlagen übernimmt der Abruf nicht aus der Umsatzliste. Dafür „PDF-Belege aus dem FNZ-Postkorb
  abrufen“ wählen (Belege des Zeitraums, höchstens 100 je Abruf) und beim Übernehmen die PDF-Dateien einschließen; sie
  laufen durch den vorhandenen FNZ-Parser. Ohne Startdatum werden keine Belege geladen.
- Vermögensverwaltung, Aktien- und Edelmetalldepots werden nur gemeldet.

## Startdatum je Konto und Saldoabgleich (24.12.2026)

„Startdatum je Konto automatisch wählen“ ist vorausgewählt. Der Abruf beginnt je zugeordnetem Geldkonto
fünf Tage vor dem letzten Tag, an dem der V10-Saldo mit einem Kontoauszug oder einem früheren
Banksaldo übereinstimmt. Fehlt ein solcher Tag, gilt der letzte Umsatz mit einer Quelle außerhalb des
Onlineabrufs: Online-Umsätze belegen nicht, dass davor nichts fehlt. Grenze sind 400 Tage; nicht
zugeordnete Konten beginnen 90 Tage zurück. Für ältere Umsätze kann die Bank eine TAN verlangen.
Ohne Haken gilt der eingegebene Zeitraum.

Nach der Übernahme vergleicht V10 den Banksaldo mit dem V10-Saldo desselben Tages. Eine Abweichung
erscheint als Warnung auf der Importseite und im „Saldoabgleich“ des Abrufs, ohne Korrekturbuchung.
Übereinstimmende Salden werden in `online-balance-confirmations.json` im Profil vermerkt und vor jeder
Verwendung erneut geprüft; nach einer Rücknahme gelten sie nicht weiter.

## Dokumente und gespeicherte Zugänge

Der PDF-Abruf und die Aufnahme der PDFs in die Importvorschau sind vorausgewählt (V10-479); beide Haken lassen sich abwählen.

Für comdirect lädt die Option die PDF-Belege der PostBox ab dem frühesten Startdatum der Konten: ohne Werbung und HTML-Mitteilungen,
neueste zuerst, höchstens 40 je Abruf. Wegen der Bankgrenze von zehn Anfragen je Minute dauert jedes PDF rund sechs Sekunden. Die Bank
markiert abgerufene Dokumente als gelesen. Schon übernommene PDFs lädt Portman nicht erneut; ältere über der Grenze folgen beim
nächsten Abruf. Nach drei Fehlern hintereinander endet der PDF-Abruf, Salden und Umsätze bleiben erhalten (V10-481).

Die Option für ING lädt die über FinTS verfügbaren PDF-Kontoauszüge. Das ist
kein vollständiger Postfachabruf. Einzeldokumente können sitzungsgebunden
heruntergeladen oder ausdrücklich in die Importvorschau aufgenommen werden.
Für Baader und Renault wurde kein nicht belegter Postfachzugriff ergänzt.

Unter „Vorhandene Bankzugänge übernehmen“ können bisherige V10-Zugänge oder
V09-Zugänge in das aktuelle Profil kopiert werden. V09 verwendet den Scope seines
Banking-Verzeichnisses, üblicherweise `data/banking` bzw. `banking` im Profil.
Die Übernahme liest ausschließlich Windows-Credentials, keine Portfolio-Datenbank
und keine Zugangsdaten aus Dateien. Bestehende Zielzugänge werden nicht ersetzt;
die alten Einträge bleiben erhalten. Die Aktion erfolgt nur nach Betätigen des Buttons.

## Architektur und Lebensdauer

Die Weboberfläche verwendet die Online-Anwendungsschnittstelle des Workflows.
Bankadapter und Windows-API bleiben in der Infrastruktur; keine Laufzeitimporte
von V09. Native Abrufbelege sind inhaltsadressierte `.bank`-Dateien mit dem
Format `portman-online-1` und enthalten keine PIN, TAN oder OAuth-Token.
Sie werden durch einen eigenen API-Datenadapter in normale Vorschaukandidaten
übersetzt. Die vorhandenen PDF-Parser bleiben getrennt.

Die Jobverwaltung erlaubt höchstens vier gleichzeitig aktive Jobs und einen
aktiven Job je Sitzung. Fristen werden selbstständig kontrolliert: Abrufdeadline
30 Minuten, TAN-Eingabe höchstens drei Minuten, Ergebnisaufbewahrung 15 Minuten
nach Ende des Workers (Bereinigung spätestens im nächsten Fünf-Sekunden-Takt).
Auch der comdirect-RAM-Cache entfernt abgelaufene Einträge ohne weiteren Zugriff.
Zugangsdaten sind pro Datenprofil getrennt. Ergebniszugriff, TAN, Dokumente und
Vorschauerstellung sind an den Besitzer des Abrufs gebunden. Web-POSTs benötigen
weiterhin lokale Herkunft und einen CSRF-Token; Online-Antworten sind `no-store`.

## Eindeutige Wiederanlagen

Eine belegte Kaufbelastung mit eindeutiger Wertpapier- und Depotzuordnung kann automatisch um ihre Stückzahl ergänzt werden,
wenn eine passende Ausschüttung derselben Anlage und zwei vollständige Depotberichte die einzige offene Stückbewegung
belegen. Bekannte zwischenzeitliche Bewegungen werden abgezogen. Bei mehreren möglichen Käufen, Verkäufen,
widersprüchlichen Reports oder mehreren passenden Ausschüttungen bleibt die Zuordnung offen. Die tatsächliche
Kaufbelastung ist der Gesamtanschaffungswert; nicht ausgewiesene Gebühren bleiben unbekannt.
Die ursprüngliche Geldbuchung bleibt erhalten und wird um die Stückposition und deren Anschaffungstranche ergänzt.
Der Nachweis enthält beide Report-IDs und die Ausschüttungsbuchung. Eine spätere passende Kaufabrechnung kann als
Zweitbeleg zugeordnet werden. Die Rücknahme belegender Quellen wird geprüft, solange die abgeleitete Stückposition
keine unabhängige Quelle hat.

Mit Profilkopie und gezieltem regulären Import im Nutzerprofil geprüft: FIFO-Kaufwert wieder bekannt, keine zusätzliche
Geldbuchung. Automatische Ergänzung bei späterem Depotbericht, Wiederholungsabruf und Rücknahme getestet.
48 Tests und 13 Subtests bestanden.

## Automatische Übernahme (23.12.2026)

ING kann den Platzhalter 0 als Referenz für viele verschiedene Umsätze liefern. Der Platzhalter wird als Quelleninformation erhalten, aber nicht als eindeutige Bankreferenz verwendet. Auch ältere offene Vorschauen werden entsprechend normalisiert. Eindeutige, vom Kern zur Annahme freigegebene Online-Geldbewegungen werden automatisch gebucht; erkannte vorhandene Buchungen werden übersprungen. Eine offene Onlinevorschau lässt sich erneut automatisch übernehmen.

Profilkopie mit simulierten Bankantworten geprüft: eine neue Buchung automatisch übernommen, eine bestehende PDF-Buchung übersprungen, einen widersprüchlichen Umsatz in der Restvorschau belassen. Wiederholungsabruf ohne zusätzliche Buchung.

Automatische Onlineübernahme, allgemeiner Importkern und gezielte Webabläufe: 265 Tests und 45 Subtests bestanden. Die Rücknahme der Teilübernahme lässt die offene Vorschau bestehen. Gerendertes JavaScript auf Syntax geprüft.

## Prüfstand

- 63 gezielte Prüfungen für neue Onlinefunktionen, Webabläufe,
  Anwendungsschnittstelle und Architektur bestanden. Darin enthalten sind
  synthetische Abrufe aller vier Banken, TAN/Abbruch/Deadline, RAM-Bereinigung,
  mehr als 250 Umsätze, Dokumentabruf, Profiltrennung, Vorschau/Commit/Dublette,
  beide PDF-/Online-Reihenfolgen, Rücknahme und ein nachträglich leeres Depot.
- Gerenderte JavaScript-Blöcke wurden mit `node --check` geprüft. Webtests
  verwenden den echten Flask-Testclient mit isolierter SQLite-Datei.
- Breitere Import-/Depot-/Rücknahmeauswahl: 274 Tests ausgeführt; zunächst
  272 bestanden. Zwei veraltete Parser-Metadatenchecks (Version 2.0 bzw. 28 Handler)
  wurden auf die registrierte Pluginversion bzw. 29 vollständig implementierte
  comdirect-Handler einschließlich Hauptversammlung korrigiert und gezielt
  erneut erfolgreich geprüft. Keine Fachprüfung dafür entfernt.
- Ruff F über die betroffenen Module und Tests bestanden. In der Sandbox sind
  native Windows-Hardlinks gesperrt; für diese Prüfungen wurde ausschließlich
  der Dateiverknüpfungsaufruf durch eine exklusive Testkopie ersetzt. Die
  produktive Originalablage und ihre Schutzprüfungen bleiben erhalten.
- Kein echter Banklogin, keine echte TAN, keine Änderung echter Bank- oder
  Depotdaten und keine Serveraktualisierung. Bankfreischaltung und die aktuelle
  Antwort einzelner Banken sind durch diese Tests nicht bestätigt.
- Unabhängige Prüfung vor einem Merge und Nutzerprüfung mit separatem Profil
  stehen noch aus. FinTS-Verfahren mit manueller textueller TAN bleiben wie
  bisher unterstützt; decoupled/Matrix/HHD-Verfahren werden weiter abgewiesen.

Zum Wiederholen im V10-Verzeichnis `src` und `tests` auf den Pythonpfad setzen
und `python -m unittest test_online_banking test_web_online_banking
test_web_architecture test_application_contracts` ausführen. Für die breitere
Auswahl zusätzlich `test_import_workflow`, `test_ing_statement_import`,
`test_baader_report_snapshot`, `test_deka_report_snapshot`, `test_fnz_depot_snapshot`,
`test_web_snapshot_accept` und `test_web_rollback` verwenden.
