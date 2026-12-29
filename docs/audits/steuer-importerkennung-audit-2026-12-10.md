# Audit: Steuern und Importerkennung

Stand: 10.12.2026
Umfang: statische Prüfung der Steuerableitung und PDF-/Importpipeline in `portman-v09` und `portman-v10`, ergänzt um bestehende Testmatrix und dokumentierte Regressionen. Keine Steuerberatung; keine Tests in diesem Audit ausgeführt.

## Zusammenfassung

Die Importpipeline weist mehrere gute Schutzmechanismen auf: Parserwahl mit Konfidenz, OCR-Warnungen, Review-Pflicht bei Layoutproblemen, Prüfung der Parserausgabe und dokumentierte Dubletten-/Saldo-Invarianten. Der Steuerledger baut Werte aus Belegen und Steuerereignissen mit Herkunfts-/Konfliktfeldern auf. Die Vorabpauschale in V10 nutzt exakte rationale Arithmetik und erhält unbekannte Eingaben als `None`.

## Befunde

### A1 – Steuerarten-Mapping kann bei unbekannten/kombinierten Tax-Items unvollständig sein (mittel)

`portman-v09/src/portman/automatic_tax_detail.py`: `_tax_parts()` mappt nur vier normalisierte Kategorien. Nicht erkannte `kind`-Werte werden still ausgelassen. Bei mehreren Positionen derselben Art wird der Wert überschrieben statt addiert. Das kann die Detailansicht von der Gesamtsteuer abweichen lassen, ohne hier einen Konflikt zu markieren. Empfehlung: unbekannte Arten als Konflikt/Provenienz aufführen und gleiche Arten summieren; Tests für Duplikate und unbekannte Arten.

### A2 – Transaktions-Labelzugriff ist nicht fehlertolerant (niedrig bis mittel)

Im selben Modul greift `_transaction_values()` mit `labels[tx['kind']]` auf ein geschlossenes Mapping zu. Ein neuer oder fehlerhafter Typ löst `KeyError` aus und kann die Ledger-Erzeugung abbrechen. Empfehlung: kontrollierter Fallback plus expliziter Validierungsfehler mit Transaktionsreferenz.

### A3 – Tax-Detail-Summen benötigen systematische Konsistenzprüfung (mittel)

Die Ledger-Ableitung verarbeitet Steuerereignisse und Transaktionen getrennt und verwendet teils `paid_taxes`, teils Einzelkomponenten. Das ist fachlich sinnvoll, aber fehlende Komponenten und Vorzeichenabweichungen müssen nachvollziehbar bleiben. Die vorhandenen ING-Korrektur- und Baader-Tests dokumentieren einzelne Invarianten; aus der statischen Prüfung ist keine durchgängige Summenabstimmung über alle Banken/Formate erkennbar. Empfehlung: bankübergreifende Invariante `Summe Komponenten == Gesamtsteuer` mit expliziter Toleranz/Unbekannt-Status, ohne fehlende Werte als Null zu behandeln.

### A4 – Parserauswahl bei geringer Trennschärfe ist abgesichert, aber generischer Fallback bleibt Risiko (mittel)

`portman-v09/src/portfolio_v5/pdf_importer.py`: Bei expliziter Pluginwahl wird bei nahezu gleicher Konfidenz zweier Handler die Auswahl verweigert. OCR mit geringer Sicherheit wird nicht übernommen; Layoutfallback markiert Belege zur Prüfung. Ohne Plugin wird jedoch `parse_generic_document()` verwendet. Die Review-/Vollständigkeitslogik muss daher sicherstellen, dass generisch extrahierte Positionen nie als vollständiger Bestand gelten, wenn kein Vollständigkeitsnachweis vorliegt. Die dokumentierte Testmatrix nennt dafür passende Schutztests; erneute Ausführung war nicht Teil dieses Audits.

### A5 – Fehlertexte können OCR-/Parserdetails enthalten (niedrig, Datenschutz/UX)

Der OCR-Fehlerpfad hängt `error` direkt an eine Warnung. Je nach Bibliothek kann der Text lokale Pfade oder technische Details enthalten. Empfehlung: technische Ursache protokollieren, Nutzermeldung bereinigen; keine Dokumentnamen oder Kontodaten in öffentlichen Reports.

## Positive Kontrollen

- V10 `application/advance_tax.py`: rationale Bruchrechnung, Rundung nur in Anzeige, fehlende Eingaben bleiben unbekannt; Vergleich kennt `match`, `rounding`, `deviation`, `unknown`.
- V09 PDF-Pipeline: OCR-Ergebnis wird nur ab Sicherheitsgrenze verwendet; Warnungen verlangen Prüfung; Parserfehler werden in Batchfehler überführt.
- `docs/importer_test_matrix.md` dokumentiert Tests für fehlende Seiten, falsche Summen, Steuererstattungen, Vorabpauschale, Doppelerfassung und Cash-Richtung.
- V10 Commit erfolgt über Repository-Grenze (`infrastructure/import_workflow.py`), damit Reconciliation-Hooks erhalten bleiben.

## Grenzen und nächste Schritte

Dieser Bericht ist eine statische Code-/Dokumentenprüfung. Die referenzierten Tests wurden nicht ausgeführt; Aussagen zu Testständen stammen ausschließlich aus der vorhandenen Dokumentation und sind kein aktueller Laufnachweis. Der Fokus lag auf den sichtbaren Steuerledger-/Vorabpauschale-/PDF-Erkennungspfaden, nicht auf einer vollständigen fachlichen Steuerprüfung aller Bankplugins.

Priorität: A1 und A3 mit gezielten Tests absichern; danach Parser-Fallback und Meldungsbereinigung prüfen. Keine echten Portfolio- oder Kontodaten wurden verwendet.

## Ergänzung: V10 (10.12.2026)

Geprüft wurden `portman-v10/src/portman_v10/application/advance_tax.py`,
`infrastructure/parser_adapter.py`, `infrastructure/import_workflow.py` und die
Steuerabfragen in `infrastructure/sqlite_store.py`; Tests und Spezifikationen
wurden statisch gelesen. Es wurden keine Tests ausgeführt und keine Änderungen
an der Implementierung vorgenommen.

### V10-B1 – Steuerbezug filtert Ereignisse, nicht deren Steuerbestandteile (Prüfbedarf, mittel)

`SQLiteStore._tax_year_events()` beschränkt bei einem Steuerbezug die Ereignisse
auf Vorgänge mit mindestens einer Position auf einem zugeordneten Konto. Danach
liest die Funktion sämtliche Steuer- und sonstigen Komponenten des Ereignisses,
ohne sie nach Konto/Steuerbezug zu filtern. Falls ein Vorgang Komponenten für
mehrere Konten oder Steuerinhaber enthält, kann die Steueransicht eines Bezugs
Werte des anderen Bezugs enthalten. Die aktuelle Testdatei
`tests/test_tax_store.py` belegt getrennte Steuerbezüge, aber in der statisch
geprüften Matrix keinen solchen gemeinsamen Vorgang. Vor einer Korrektur muss
geklärt werden, ob die Daten- und Parserverträge Komponenten konto-genau
zuordnen; falls ja, braucht es einen Regressionstest mit einem Ereignis und zwei
Steuerbezügen, andernfalls darf der Fall nicht stillschweigend als gefiltert
gelten.

### V10-B2 – Parsererkennung ohne lesbare Textebene (bekannte Einschränkung)

`PortmanParserAdapter.parse_path()` weist PDFs ohne Textebene als unvollständig
zurück und stellt ausdrücklich klar, dass OCR nicht Teil dieses V10-Pfads ist.
Das verhindert eine scheinbar erfolgreiche automatische Erkennung, lässt aber
gescannte Steuerbelege und Scans ohne Textebene unerkannt. Das ist anhand der
vorliegenden Projektregeln eine dokumentierte Funktionsgrenze, kein bestätigter
Fehler. Importoberfläche und Nutzerdokumentation sollten den Zustand eindeutig
als „Textebene fehlt/OCR nicht verfügbar“ zeigen, statt einen Parserfehler oder
eine nicht unterstützte Belegart zu suggerieren.

### Geprüfte Schutzmechanismen

- Mehrdeutige Handlerauswahl wird abgelehnt; Handler außerhalb des freigegebenen
  V10-Umfangs werden nicht übernommen. Die Parserausgabe durchläuft
  `validate_parsed_document()`.
- Steuerjahressummen werden nach Valuta (sonst Buchungstag) gebildet, getrennt
  nach Komponente, Unterart und Währung. Fehlende Beträge bleiben unbekannt;
  kumulierte Bankstände werden als letzter Stand statt als Summe behandelt.
- Die Vorabpauschale arbeitet mit rationalen Werten; fehlende Eingaben werden
  laut Implementierung nicht als Null ersetzt.
- V10 hat gezielte Tests, darunter `test_tax_store.py`, `test_advance_tax.py`,
  `test_parser_adapter_missing_codes.py`, `test_parser_adapter_iban_reference.py`
  und bankspezifische Importtests. Aus der statischen Sichtung folgt daraus kein
  aktueller Laufnachweis.

### Priorität

1. V10-B1 mit Datenmodell/Parserverträgen und gezieltem gemeinsamen
   Mehrkontenereignis-Test klären.
2. Für Steuerimporterkennung synthetische Fälle für Scan ohne Textebene,
   mehrdeutige Parserwahl, fehlende Steuerkomponenten und unterschiedliche
   Währungen in der vorhandenen Testsuite abgleichen.
3. Danach relevante Tests gezielt ausführen; dieser Audit hat keine Tests
   gestartet.
