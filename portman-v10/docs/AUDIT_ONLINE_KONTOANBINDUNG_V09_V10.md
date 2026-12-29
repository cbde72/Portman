# Online-Kontoanbindung: V10 im Vergleich zu V09

**Folgestand 13.12.2026:** Die nachfolgenden ursprünglichen Befunde sind durch
Korrekturen und Funktionsergänzungen bearbeitet. Aktueller Umsetzungs- und
Prüfstand: [Online-Kontoanbindung](ONLINE_KONTOANBINDUNG.md). Der ursprüngliche
Audittext bleibt als Ausgangsbefund erhalten; seine Aussagen „Korrekturen offen“
beschreiben den Zustand vor dieser Umsetzung.

Stand: 13.12.2026. Geprüft wurde der lokale Arbeitsbaum auf Basis von Commit
`6cb7f08`, einschließlich uncommitteter und unversionierter Onlinebanking-Dateien.
Der Bericht beschreibt deshalb keinen veröffentlichten Release und keinen Serverstand.

## Ergebnis

V10 besitzt eine neue, rein lesende Onlineansicht unter `/neu/onlineabruf`.
Die Adapter für ING/FinTS, Baader/FinTS und comdirect/REST sind weitgehend aus
V09 übernommen. Die Anbindung ist derzeit jedoch nicht funktionsgleich und
enthält einen reproduzierten Fehler im gemeinsamen Ergebnisvertrag: Sobald ein
Adapter ein Kontenergebnis aufbaut, wird ein nicht vorhandenes DTO-Feld übergeben.
Ein erfolgreicher Login allein würde diesen Fehler nicht ausschließen.

V09 besitzt zusätzlich Renault, Importvorschau, Konten-/Depotzuordnung,
dauerhafte Übernahme mit Dublettenprüfung/Rücknahme sowie gemeinsame
Synchronisation gespeicherter Bankzugänge. Diese Abläufe fehlen in der
V10-Onlineansicht; deren Oberfläche weist ausdrücklich auf die flüchtige Anzeige hin.

## Bestätigte Fehler und Risiken

### P1 – Ergebnisvertrag verhindert reguläre Abrufe aller drei V10-Banken

- [V10-ImportBatch](../src/portman_v10/infrastructure/online_banking_models.py#L85)
  besitzt kein Feld `source_sheet`.
- [ING](../src/portman_v10/infrastructure/online_ing_banking.py#L272),
  [comdirect](../src/portman_v10/infrastructure/online_comdirect_banking.py#L279)
  und die [FinTS-Historie](../src/portman_v10/infrastructure/online_ing_history.py#L81)
  erzeugen `ImportBatch(..., source_sheet=...)`. Baader verwendet denselben
  ING-Abrufpfad.
- Folge: `TypeError: ImportBatch.__init__() got an unexpected keyword argument
  'source_sheet'`. ING verpackt ihn in eine Bankfehlermeldung mit Diagnose
  `TypeError`; comdirect meldet allgemein einen fehlgeschlagenen Abruf.
- Nachweis: Identische synthetische Saldoantworten liefern in V09 `12.34`,
  während V10 an diesem Vertrag scheitert. Keine echte Bankverbindung verwendet.
- Korrektur: DTO und sämtliche Aufrufstellen abstimmen; anschließend vollständige
  simulierte Abrufe über die Web-Jobschicht für alle drei Provider absichern.

### P2 – Abbruch wird nicht an die Bankadapter weitergegeben

Der [Job-Worker](../src/portman_v10/infrastructure/online_banking.py#L149)
übergibt seinen vorhandenen `cancelled`-Callback weder an comdirect noch an
ING/Baader. Die Adapter verwenden dadurch standardmäßig `lambda: False`.
Der Job bemerkt den Abbruch erst nach Rückkehr des gesamten Abrufs. Ausstehende
Folgeanfragen, comdirect-Limitwartezeiten oder Push-Freigabeabfragen können
weiterlaufen. Die TAN-Eingabe im Job selbst lässt sich abbrechen.

V09 übergibt den Abbruchzustand des Workers an den Adapter, z. B. in
[INGWorker.run](../../portman-v09/src/portman/ing_dialog.py#L26).
Synthetisch für alle drei V10-Aufrufpfade bestätigt. Korrektur: Callback
durchreichen; Abbruch während Pagination, Wartezeit und TAN-Ablauf prüfen.

### P2 – Umsätze jenseits der neuesten 250 sind nicht erreichbar

Die [V10-Tabelle](../src/portman_v10/web/templates/neu/onlineabruf.html#L157)
zeichnet ausschließlich `tx.slice(0,250)`. Es gibt einen Hinweis, aber keine
weitere Seite, Nachladefunktion oder Exportmöglichkeit. Ein größerer Zeitraum
kann daher vollständig abgerufen sein, ohne vollständig prüfbar zu sein.
Die Daten sind dadurch nicht bereits bei der Bankabfrage abgeschnitten;
der Verlust betrifft die erreichbare Anzeige. Korrektur: blätterbare oder
nachladbare Tabelle mit Suche, ohne stille Begrenzung auf 250 Zeilen.

### P2 – Ablauf löscht Ergebnisdaten nicht selbstständig aus dem Speicher

Die [Bereinigung](../src/portman_v10/infrastructure/online_banking.py#L61)
wird beim Start eines weiteren Jobs aufgerufen. Ein Statuszugriff auf einen
abgelaufenen abgeschlossenen Job entfernt ebenfalls dessen Eintrag. Ohne
weiteren Start oder Zugriff verbleiben Ergebnisse jedoch über die 15 Minuten
hinaus im Prozessspeicher, gegebenenfalls bis zum Serverende. Das 30-Minuten-Limit
laufender Jobs wird ebenfalls erst durch einen Zugriff geprüft.

Codebefund, kein Langzeitbetrieb gemessen. Korrektur: zeitgesteuerte Bereinigung,
eigene Abrufdeadline und begrenzte Zahl gleichzeitig laufender Jobs. Die fehlende
Weitergabe des Abbruchcallbacks muss davor behoben sein.

## Funktionsvergleich

Die Adapterzeilen beschreiben vorhandenen Code, keine erfolgreiche Livefreigabe.
Der P1-Fehler betrifft die reguläre Ergebnislieferung in V10.

| Funktion | V09 | V10 |
|---|---|---|
| ING: Salden, Depotbestand, Umsatzhistorie | FinTS-Adapter, Vorschau/Übernahme | FinTS-Adapter, flüchtige Anzeige; P1 |
| Baader / ZERO | FinTS, UPD-Konten, interaktive manuelle TAN | gleicher Adapteransatz; P1 |
| comdirect | REST, manuelle TAN/Push, Pagination, RAM-Cache, Requestlimit | nahezu derselbe Client; P1 und fehlender Abbruchcallback |
| Renault Bank direkt | eigener FinTS-Adapter und Dialog | kein Provider und keine Auswahl |
| ING-PDF-Kontoauszüge | optionaler FinTS-Abruf, Bankarchiv | Hilfscode vorhanden, Web-Job setzt `fetch_documents=False` |
| Bankdaten dauerhaft übernehmen | Vorschau, Zuordnung, Repository-Übernahme | keine Übernahme aus der Onlineansicht |
| Dubletten/Rücknahme für Onlineimporte | vorhandene Importabläufe und Tests | keine Online-Importschnittstelle; daher hier nicht anwendbar |
| Mehrere gespeicherte Banken zusammen synchronisieren | `BankSyncDialog` und OnlineSyncMixin | einzelne Abfrage pro Formular |
| Zugangsdaten speichern | Windows Credential Manager, auf Banking-Verzeichnis begrenzt | Windows Credential Manager, ein fester Schlüssel je Bank/Windows-Nutzer |
| Vorhandene V09-Zugänge automatisch verwenden | V09-eigene Schlüssel | keine Übernahme/Migration der V09-Schlüssel |
| Zugangsdaten für mehrere Profile trennen | Verzeichnisscope | V10-Profile teilen denselben Schlüssel je Bank |
| Herkunftsschutz der Webaktionen | Desktopdialoge | lokale Hosts, sitzungsgebundener CSRF-Token, `no-store` für Onlineabruf |

Belege für V09-Abläufe:
[OnlineSyncMixin](../../portman-v09/src/portman/gui/online_sync.py#L5),
[Einzelabruf mit Depotzuordnung](../../portman-v09/src/portman/gui/online_sync.py#L96),
[Renault-Adapter](../../portman-v09/src/portman/renault_banking.py),
[V09-Credential-Scope](../../portman-v09/src/portman/ing_credentials.py#L28).
V10: [Jobschicht](../src/portman_v10/infrastructure/online_banking.py),
[Credential-Schlüssel](../src/portman_v10/infrastructure/windows_credentials.py#L30),
[Webrouten](../src/portman_v10/web/server.py#L4111).

Beide Codebasen begrenzen FinTS auf manuelle textuelle TAN-Verfahren;
decoupled/Matrix/HHD-Verfahren werden dort abgewiesen. Das ist bei den
verglichenen Adaptern keine neue V10-Regression. Welche Bankverfahren aktuell
tatsächlich freigeschaltet sind, wurde nicht online verifiziert.

## Automatische Prüfung

- Sechs synthetische Vergleichsprüfungen erfolgreich: V09-FinTS/REST liefern
  Salden, V10-Vertragsfehler werden reproduziert, fehlende Abbruchweitergabe
  wird für alle drei Provider nachgewiesen. Diese erfolgreichen Prüfungen
  bestätigen ausdrücklich Fehler; sie sind keine Freigabe der V10-Anbindung.
- Acht gezielte vorhandene V09-Tests bestanden: FinTS-Salden/Depot, Abbruch,
  Baader-TAN/UPD, comdirect-Abruf/Tokenfreigabe/Pagination und getrennte
  Kontoauszugs-/Umsatzvorschau.
- Ruff F über die neun V10-Onlinebanking-/Credential-Module bestanden.
- Unter `portman-v10/tests` keine gezielten Tests für `OnlineBankingJobs`,
  `WindowsBankCredentialStore` oder die drei neuen Bankadapter gefunden.
- Die zusätzliche V09-Renault-Testauswahl war wegen eines PySide6-QtCore-
  DLL-Ladefehlers in der V09-Umgebung nicht ausführbar. Auch das automatische
  pytest-Qt-Plugin scheiterte zunächst daran. Die acht genannten Tests liefen
  anschließend ohne Plugin-Autoload und ohne die Renault-Testdatei erfolgreich.
- Scratch-Prüfskripte im gitignorierten `portman-v10/tmp/`:
  `audit_online_banking.py` und `run_v09_online_baseline.py`. Keine echten
  Zugangsdaten gelesen, keine Bankanmeldung, keine Abrufdaten persistiert.

## Empfohlene Reihenfolge und offene Nutzerprüfung

1. Ergebnisvertrag und Abbruchweitergabe korrigieren, dazu dauerhafte Tests.
2. Vollständige Umsatzanzeige und zuverlässigen Ablauf der Jobdaten ergänzen.
3. Mit separatem Testprofil je Bank Anmeldung, TAN, Saldo, Bestände und einen
   kleinen Umsatzzeitraum prüfen. Nicht erneut anmelden, solange der lokale
   Ergebnisvertrag bereits nachweislich fehlerhaft ist.
4. Falls V09-Funktionsgleichheit gewünscht ist: Renault und Dokumentabruf
   ergänzen, danach eine eigene V10-Anwendungsschnittstelle für Vorschau,
   Zuordnung, geprüfte Übernahme und Rücknahme entwerfen.

Implementierung der Korrekturen und reale Nutzerprüfung sind offen. Im Rahmen
dieses Audits wurden keine produktiven Banking-Dateien geändert.
