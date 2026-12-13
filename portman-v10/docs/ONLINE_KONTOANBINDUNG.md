# Online-Kontoanbindung in V10

Stand: 13.12.2026, lokaler uncommitteter Arbeitsstand auf Basis von `6cb7f08`.
Die neue Oberfläche liegt unter `/neu/onlineabruf`.

## Bedienung

1. V10-Webserver nach dem Update neu starten: `./start_v10_web.ps1` im
   V10-Verzeichnis. Ein eigenes Testprofil verwenden, bevor echte Daten übernommen werden.
2. Unter „Onlineabruf“ ING, Baader / ZERO, comdirect oder Renault Bank direkt
   auswählen. FinTS benötigt Zugangsnummer, PIN und Produkt-ID; comdirect
   zusätzlich seine API-Clientdaten. Zugangsdaten lassen sich für das aktuelle
   V10-Profil im Windows-Anmeldeinformationsspeicher speichern.
3. Zeitraum wählen und abrufen. Ohne Startdatum wird keine Umsatzhistorie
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
6. „Importvorschau erstellen“ legt normalisierte Abrufbelege ab und öffnet die
   bestehende V10-Importkontrolle. Erst deren bestätigte Übernahme bucht Daten.
   Dublettenprüfung, Revisionskontrolle und Rücknahme einzelner/mehrerer Importe
   verwenden denselben Kern wie Dateiimporte. Wiederholtes Absenden desselben
   Abrufs öffnet dieselbe Vorschau.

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
Korrekturbuchungen. Depotbestände sind gesonderte Stichtagsberichte mit
ausdrücklicher Bestätigung. Sie erzeugen keine geschätzten Käufe. Ein von der
Bank ausdrücklich vollständig bestätigtes leeres Depot ist ein gültiger Bericht.

## Dokumente und gespeicherte Zugänge

Die Option für ING lädt die über FinTS verfügbaren PDF-Kontoauszüge. Das ist
kein vollständiger Postfachabruf. Einzeldokumente können sitzungsgebunden
heruntergeladen oder ausdrücklich in die Importvorschau aufgenommen werden.
Für Baader, Renault und comdirect wurde kein nicht belegter Postfachzugriff ergänzt.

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
