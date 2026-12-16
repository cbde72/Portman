# Parserprüfung – Stand 11. November 2026

## Aktueller Versions- und Prüfnachweis

Die lokale V10-`.venv` verwendet das ParserLab-Wheel `portman_parsers-0.10.2-py3-none-any.whl`; Paket/API/Ergebnisschema sind `0.10.2` / `0.12` / `1.13.0`. `requirements-parser-local.txt` pinnt dieses lokale Wheel. Der portable Pin in `requirements-parser.txt` bleibt separat auf dem veröffentlichten Stand 0.7.0. Der versionsspezifische Installations- und Korpusnachweis steht unter „Parserauftrag 4.17“ weiter unten.

Der ältere Installationsnachweis für 0.9.1 ist historisch und wird durch den Nachweis für 0.10.2 ersetzt. Parser- und Korpusprüfungen ersetzen keine V10-End-to-End-Integration der neuen Parserfälle. Originalbelege wurden nicht geprüft.

Am 10. November 2026 bestand die ParserSuite gegen Wheel 0.8.11 mit `PYTHONPATH=<Wheel-Installationsziel>;src`: 357 Tests. Ruff über `portman-parsers/src` und `portman-parsers/tests` bestand. Eine frühere Prüfung gegen die veraltete ParserLab-`.venv`-Installation wird dadurch ersetzt.

Die aktuelle Parserlieferung samt V10-81/83/Parseranteilen von V10-82/85 sowie V10-86/94 ist in `PortmanParserLab/portman-parsers/docs/PARSERAUFTRAG_STATUS.md` dokumentiert. Die Abdeckung ist synthetisch; daraus folgt keine allgemeine Freigabe für nicht geprüfte Originallayouts. V10-Kernintegration und Nutzerprüfung bleiben separat.

## V10-Adapter für ING, Baader, Deka und FNZ/finvesto – 9. November 2026

Der V10-Adapter lässt die im lokalen Parser-Wheel ausführbaren Handler dieser
vier Quellen bis zur Vorschauerzeugung zu. Dabei bleiben Handler-ID und
Parserstatus maßgeblich: Fehlt die Implementierung oder meldet die Registry
keine Ausführbarkeit, weist V10 das Dokument weiterhin zurück. Parsercode und
Parser-Wheel wurden hierfür nicht geändert.

Die Adapterfreigabe bedeutet ausdrücklich keine Buchungsfreigabe. Nur die
separat in `parser_adapter.py` genannten Handler-/Ereignis-Kombinationen dürfen
eine Buchung erzeugen. Andere Ereignisse erscheinen als prüfpflichtige
Vorschaukandidaten; Stichtagsinformationen bleiben Informationen. Baader
`wertpapierabrechnung` bleibt auf den bereits implementierten Zweitbelegpfad
beschränkt. In diesem Adapter-Schritt wurden keine Belege erneut ausgewertet;
Layoutqualität und manuelle Nutzerprüfung bleiben offen.

## Historischer Funktionsstand 0.7.0 – 6. November 2026

Am 6. November 2026 verwendete V10 den vollständig geprüften Parserfunktionsstand aus
`bdc8eb82ea2bd68a760f62716546e898a30023a6`. Der geprüfte Parserdiff wurde auf
`main` aufgesetzt und liegt im offenen PR #68 auf Branch
`codex/portman-parsers-0.7.0-main`, Kopfcommit
`227eaafb4fb49e4357006546a0855ea7a0668c0a`:

- Paketversion `0.7.0` in `pyproject.toml` und `portman_parsers.__version__`,
- aktualisierte README mit 35 ausführbaren und 7 reinen Metadaten-Handlern,
- Vertragstest für die Paketversion.

Die öffentliche `API_VERSION` bleibt `0.6`, das serialisierte Ergebnisschema
bleibt `1.6.0`. Zwischen der zuvor geprüften API und dem neuen Funktionsstand
wurden keine DTO- oder Serialisierungsverträge geändert; eine Erhöhung wäre
daher irreführend. Paketversion 0.7.0 kennzeichnet die zusätzlichen und
gehärteten Parserimplementierungen.

## Reproduzierbare Bindung

`requirements-parser.txt` enthält den Pin auf den vollständigen PR-Kopfcommit
über `https://github.com/cbde72/Portman`. Der Branch wurde gepusht und der
Commit ist remote auflösbar. Ein Release-Tag wurde nicht angelegt.

Für die lokale Prüfung bindet `requirements-parser-local.txt` denselben Commit
über den separaten Git-Worktree
`C:\Users\chris\Desktop\programming\PortmanParsers070Main`. Pip baut daraus ein
normales Wheel. Es entsteht weder eine editable Parserinstallation noch ein
Verweis auf den veränderlichen ursprünglichen Worktree `PortmanNL`.

Der Remote-Pin wurde in einer frischen Umgebung
`C:\Users\chris\AppData\Local\Temp\portman-v10-pr68-verify` installiert.
Pip löste den vollständigen Commit auf GitHub auf und installierte ein Wheel
`portman-parsers-0.7.0`. `direct_url.json` bestätigt URL
`https://github.com/cbde72/Portman.git` und Commit
`227eaafb4fb49e4357006546a0855ea7a0668c0a`.

## Ausführbare Handler

Die feste Allowlist enthält 42 Handler. In 0.7.0 sind 35 ausführbar:

- comdirect: neun Wertpapier-/Steuerhandler, Finanzreport und neun
  Portfolio-Performance-informierte Handler,
- Baader: Quartals- und Jahresdepotauszug, Dividende, Vorabpauschale,
  Depotübertrag und Wertpapierabrechnung,
- ING: Dividende, Kauf, Verkauf, Vorabpauschale, Steuerverrechnung und
  Jahresdepotauszug,
- Deka: Quartalsbericht/Jahresdepotauszug,
- FNZ/finvesto: Umsatzabrechnung und Depotauszug,
- Bank of Scotland: Kontoauszug.

Renaults sechs Handler und der generische Kontoauszug bleiben Metadaten.
`pbb_direkt` und `baader_krypto` bleiben blockiert. Ausführbar bedeutet eine
konkret registrierte und getestete Implementierung, nicht eine pauschale Zusage
für jedes historische Layout. Issues, Evidence und explizit unbekannte Werte
müssen im späteren V10-Adapter erhalten bleiben.

## Vertrag und Abhängigkeiten

Eingabe ist `PdfDocument`, die Erkennung liefert `Detection`, das Ergebnis
`ParsedDocument`. Relevante DTOs sind unter anderem `FinancialEvent`,
`CashMovement`, `SecurityMovement`, `SecurityTrade`, `TaxEvent`, `FeeEvent`,
`AccountBalance` und `DepotSnapshot`. Beträge und Mengen sind `Decimal`.
Steuer-/Kostenkomponenten erzeugen nicht selbstständig Geldbewegungen und
Bestandsnachweise keine synthetischen Käufe.

Pflichtabhängigkeiten bleiben `pypdf>=6,<7` und `PyYAML>=6,<7`. Das optionale
Extra `pypdfium2>=4,<6` unterstützt die Textfallback-Extraktion. Der synthetische
Baader-PDFium-Test ist bestanden. Eine Prüfung mit autorisierten realen,
beschädigten Baader-PDFs steht weiterhin aus; solche PDFs oder Kontodaten werden
nicht in Git aufgenommen.

## Historische Prüfungen für Parser 0.7.0

Im separaten Parser-Worktree wurde mit Python 3.14.3 in einer eigenen `.venv`
ausgeführt:

- vollständige Parsersuite mit installiertem PDFium-Extra: 268 bestanden,
- Wheel-Build: `portman_parsers-0.7.0-py3-none-any.whl` erfolgreich,
- Versionsprüfung: Paket 0.7.0, API 0.6, Schema 1.6.0,
- frische Remote-Installation in V10-`.venv` und 4 V10-Vertragstests bestanden,
- Ruff für die tatsächlich geänderten Python-Dateien: bestanden.

Die frische Remote-Umgebung verwendete Python 3.14.3 unter
`C:\Users\chris\AppData\Local\Temp\portman-v10-pr68-verify`. `direct_url.json`
bestätigt den Remote-Commit; der Import erfolgt aus deren `Lib\site-packages`.

Der vollständige Ruff-Lauf meldet 181 bereits im Basiscommit vorhandene
Pyflakes-Befunde, vor allem wegen des Sternimports in `comdirect.py` und
ungenutzter Altimporte. Sie wurden nicht im Versionierungsauftrag refaktoriert;
die vollständige Testsuite bleibt grün. Das unabhängige lesende Review fand
keine blockierenden oder mittleren Befunde. Sein niedriger Befund zur fehlenden
Kopplung von `__version__` und Distributionsmetadaten wurde im finalen Commit
durch einen zusätzlichen Vertragstest behoben.

## V10-Vorgangsabdeckung – Prüfung vom 7. November 2026

Quelle ist `default_registry()` aus der installierten Paketversion 0.7.0. Sie
führt 19 ausführbare comdirect-Handler in drei Plugins. „Ausführbar“ sagt nur,
dass der Parser einen Handler anbietet. V10 gibt Übernahme nur für die in der
Tabelle ausdrücklich freigegebenen Handler-/Ereigniskombinationen frei.

| Plugin / Handler | Tatsächlich gelieferter Vorgang | V10-Wirkung / Stand | Nachweis oder konkreter Rückhaltegrund |
|---|---|---|---|
| `user.comdirect-ertraege / wertpapierkauf` | `BUY`, Geld- und Mengenbewegung | Übernahme mit Parservorzeichen; Zuordnung zu Konto und Instrument sowie sichere Referenz erforderlich | Synthetischer Parser-PDF-Kauf; autorisierte ‹WKN›-Originalbelege vollständig in separater temporärer SQLite-Datenbank geprüft: Vorschau, bestätigter Erstimport mit Instrumentanlage, idempotenter Wiederimport und Wiederverwendung desselben Instruments beim zweiten Beleg |
| `user.comdirect-ertraege / wertpapierverkauf` | `SELL`, Geld- und negative Mengenbewegung | Übernahme bei vollständigen Zuordnungen und sicherer Referenz | Synthetischer echter Parserlauf und SQLite-Commit: `‹Betrag›`, `−‹n› Stück`; ohne Referenz bleibt die Dublettenprüfung offen |
| `user.comdirect-ertraege / einloesung` | `REDEMPTION`, Geldgutschrift und negative Menge | Übernahme bei vollständigen Zuordnungen und sicherer Referenz | Synthetischer echter Parserlauf und SQLite-Commit; Rücknahme-/Korrekturfälle werden nicht als normale Einlösung freigegeben |
| `user.comdirect-ertraege / dividendengutschrift` | `DIVIDEND`, tatsächliche Geldgutschrift; keine Mengenbewegung | Übernahme nur der Nettogutschrift, wenn Konto und Referenz eindeutig sind | Echter Parserlauf und SQLite-Commit; `‹Betrag›`, keine Depotposition; Parserwarnungen zu nicht benötigter Stückzahl/Instrumentidentität werden für diesen Vorgangstyp nicht als Kaufpflicht behandelt |
| `user.comdirect-ertraege / ertragsgutschrift` | `DIVIDEND`, tatsächliche Gutschrift | Übernahme nur der Geldbewegung, keine Mengenbewegung | Echter Parserlauf und SQLite-Commit; `‹Betrag›`, keine Depotposition |
| `user.comdirect-ertraege / investment_ausschuettung` | `TAX_NOTICE`, Steuerdaten, keine tatsächliche Geld-/Mengenbewegung | Information, keine Buchung; Steuerbasis und Freistellungsverbrauch bleiben Details | Echte lokale Parserabrechnung und synthetischer Parser-PDF-Test; kein „Stückzahl fehlt“-/„Settlement fehlt“-Prüfpunkt |
| `user.comdirect-ertraege / dividende_steuer_inland` | `TAX_NOTICE`, tatsächliche Steuer-/Bemessungsfelder ohne Auszahlung | Information, keine Buchung | Synthetischer echter Parserlauf; Steuerkomponenten bleiben ohne zusätzliche Geldbewegung |
| `user.comdirect-ertraege / vorabpauschale` | `ADVANCE_TAX`, Steuerberechnung/-mitteilung | Information, keine Buchung; nur tatsächlich gelieferte Steuerfelder | Synthetischer echter Parserlauf; Freistellungsverbrauch/Bemessungsbasis werden nicht als Geldbewegung gebucht |
| `user.comdirect-ertraege / kosteninformation_mifid_ii` | Kosteninformation | Dokumentinformation, keine Buchung | Synthetischer echter Parser-PDF-Test; Kostenfelder zählen nicht als Position |
| `comdirect.finanzreport / finanzreport` | Salden/Bestände oder einzelne `CASH_BOOKING`-Zeilen | Salden/Bestände Information. Eine echte Einzel-Geldbewegung mit eindeutigem Konto wird bei genau einem exakten Treffer auf Konto, Währung, signierten Betrag und Buchungstag automatisch verknüpft. Ohne exakten oder möglichen Treffer innerhalb ±3 Tagen mit denselben Geldmerkmalen wird bei fehlender sicherer Bankreferenz automatisch eine neue Buchung beim Commit angelegt; der Hinweis „Kein Treffer“ bleibt in der Vorschau. Abweichende Datums-/Mehrfachtreffer bleiben prüfpflichtig; keine automatische Zusammenführung. Webdarstellung liegt beim GUI-Agenten. | Echte Parser-PDF-Zeilen mit `‹Betrag›` und `‹Betrag›`, getrennten Quellen und Kontoabgleich. Der konkrete Bericht hat 55 Zeilen; Testlauf ordnete 48 einem angelegten Geldkonto zu, 7 brauchen Klärung. Parser liefert keine Einzelreferenz; Betrag/Datum allein führt nie automatisch zusammen |
| `portfolio-performance.comdirect / wertpapierkauf` | PP-`BUY` | Zurückgehalten | Direkter öffentlicher Parservertrag liefert PP-Geldbewegung mit Status `EXPECTED`; V10 akzeptiert nur den präzisen user-Handler mit tatsächlicher Geldbewegung |
| `portfolio-performance.comdirect / wertpapierverkauf` | PP-`SELL`, teils mit Steuerdaten | Zurückgehalten; Steuerfall ohne Geldbewegung als Parserlücke | Echte lokale Steuermitteilung wurde als PP-Verkauf erkannt und lieferte `−21,826` Parsermenge ohne Geldbewegung. V10 verwirft die Menge als Bestandswirkung und zeigt „Parserlücke … keine tatsächliche Geldbewegung“ |
| `portfolio-performance.comdirect / einloesung` | PP-`REDEMPTION` | Zurückgehalten | Parserstatus/Settlement und tatsächliche Kontowirkung sind für den V10-Übernahmepfad nicht freigegeben |
| `portfolio-performance.comdirect / dividendengutschrift` | PP-`DIVIDEND` | Zurückgehalten | PP-Geldbewegung ist `EXPECTED`, nicht als tatsächliche Gutschrift buchbar |
| `portfolio-performance.comdirect / ertragsgutschrift` | PP-`DIVIDEND` | Zurückgehalten | PP-Geldbewegung ist `EXPECTED`, nicht als tatsächliche Gutschrift buchbar |
| `portfolio-performance.comdirect / investment_ausschuettung` | `TAX_NOTICE` oder vom Selektor fehlklassifizierter PP-Verkauf | Steuerereignis ohne Bewegungen: Information; alleinige Steuer+Mengenbewegung: Parserlücke | Direkter Registry-Parserlauf plus lokale fehlklassifizierte Steuermitteilung; keine synthetische Position |
| `portfolio-performance.comdirect / dividende_steuer_inland` | `TAX_NOTICE` | Information, keine Buchung | Öffentlicher Parservertrag; sofern Steuerereignis ohne tatsächliche Geldbewegung geliefert wird |
| `portfolio-performance.comdirect / vorabpauschale` | `ADVANCE_TAX` | Information, keine Buchung | Öffentlicher Parservertrag; keine Steuerbasis als Geldbewegung |
| `portfolio-performance.comdirect / finanzreport` | Snapshot-Information oder einzelne Reportereignisse | Snapshot Information; Reportbewegungen getrennt, aber noch nicht übernehmbar | Öffentlicher Parservertrag; fehlende sichere Einzelreferenz und PP-Status verhindern Dublettensicherheit |

### Fachliche Regeln der V10-Abbildung

- Die adapterseitigen Pflichtangaben hängen von tatsächlichen Bewegungen ab.
  Fehlende Stückzahl-/Settlementfelder blockieren nur Vorgänge, die eine
  Parser-Mengenbewegung bzw. Geldbewegung erwarten. Eine echte `DIVIDEND`-
  Gutschrift benötigt keine Stückzahl und erzeugt keine Depotposition.
- Steuerereignisse ohne echte Geldbewegung bleiben bewegungsneutral. Ein
  Parser-`SecurityMovement` zusammen mit Steuerdaten und ohne `CashMovement`
  ist keine belastbare Bestandsänderung; der Kandidat bleibt als konkrete
  Parserlücke offen und die strukturierte Parsermenge steht nur in den Details.
- Kauf, Verkauf und Einlösung verwenden Parservorzeichen. Gebühren und Steuern
  bleiben Komponenten; sie werden nicht zusätzlich zur Nettobewegung gebucht.
- Fehlende sichere Bankreferenz bleibt ein roter Prüfpunkt. Datum und Betrag
  werden nicht zum automatischen Zusammenführen verwendet.
- Tests laufen mit echter Registry-/Parser-API und synthetischen PDFs in
  temporären SQLite-Datenbanken. Die lokale ‹WKN›-PDF und die weiteren echten
  Referenzbelege blieben außerhalb des Repositories.

Die V10-Übernahme der beiden PP-Finanzreport-Aliase und echter Kontoauszugszeilen
ist weiterhin offen. Die sichere Ergänzung von Finanzreportzeilen ist für die
ausdrücklich unterstützten Einzelbeleg-Handler implementiert; die Regeln
automatischer Zuordnung/Neuanlage und der erhaltene „Kein Treffer“-Hinweis sind
in `TASKS.md` unter V10-12 festgelegt. Keine dieser begrenzten Freigaben bedeutet,
dass alle comdirect-Dokumente oder Finanzreport-Layouts unterstützt sind.

## Historischer Ertragsabgleich – 7. November 2026

Der PDF-Lab-Auditstand `70b2da1ecd6c717f9884843f1f444671369cc4de` und der in
V10 installierte Parserstand sind verschieden. V10s `.venv` meldet
`portman-parsers==0.7.0`; `direct_url.json` bindet Commit
`227eaafb4fb49e4357006546a0855ea7a0668c0a`. Der Parser-Pin in
`requirements-parser.txt` wurde nicht geändert.

In `data/web-test` waren lokale Originale einer comdirect-Ertragsgutschrift
vom ‹Datum› (‹WKN›) und Ertragsgutschriften vom 26.02., 17.03., 15.09.
und ‹Datum› vorhanden. Außerdem waren Steuermitteilungen vom 17.04. und
‹Datum› vorhanden. Das SAP-PDF vom ‹Datum› und das im Auftrag bezeichnete
Investment-Ausschüttungs-PDF mit den roten Prüfpunkten fehlten. Deshalb gibt es
für diese beiden PDFs keinen identischen PDF-Lab-/Parser-/V10-Vergleich und
keinen Abgleich der SAP-Referenz `14IKXK3WUKY00GUQ`. Die Audit-Zählwerte 291,
276 und 24 sind hier nicht erneut erhoben.

Die Parserquelländerung in `../portman-parsers/src/portman_parsers/plugins/comdirect.py`
gibt erkannte Wertpapieridentität und Quellen jetzt auch auf `TAX_NOTICE`-/
`ADVANCE_TAX`-Ereignissen aus. Sie ist separat vom V10-Adapter und nicht Teil
des installierten Wheels. Der Quelltest wird mit `portman-parsers/src` im
`PYTHONPATH` ausgeführt; das ändert weder die Paketversion noch den V10-Pin.
Die V10-Vorschau behandelt `user.comdirect-ertraege/investment_ausschuettung`
ohne tatsächliche Geldbewegung saldenneutral. Belegdetails erzeugen keine
Mengenposition und fehlende Kauf-/Settlementfelder blockieren diese
Steuerinformation nicht. Andere Parserwarnungen, insbesondere mehrdeutige
Wertpapierkennungen, bleiben sichtbar.

| Belegtyp / verfügbare Probe | PDF Lab / Rohparser / V10 | Ursache | Korrektur und Nachweis |
|---|---|---|---|
| SAP-Dividendengutschrift ‹Datum› | Original fehlt; alle drei Stufen nicht vergleichbar | Autorisiertes PDF lokal nicht gefunden | Offen; Name, WKN/ISIN und Referenz noch am Original abzugleichen |
| Ertragsgutschrift | Lokale 2021-/2025-Originale vorhanden; V10 hat einen tatsächlichen Gutschriftpfad für `DIVIDEND`. Identischer PDF-Lab-Auditlauf für dieselben Dateien wurde nicht ausgeführt | Keine reproduzierte Abweichung am konkreten Nutzerbeleg | Fachpfad mit Parser-/SQLite-Tests abgedeckt; reale Belegübernahme mit Kontoauswahl und Referenz bleibt Nutzerprüfung |
| Investment-Ausschüttung | Roter Originalbeleg fehlt. Synthetische Standardhandlerprobe: Parser erkennt Steuerinformation; V10 zeigt keine Buchung. Zusätzlich lokale Parserquelländerung für Wertpapieridentität | Steuerhandler gab Wertpapierkennung nicht an Ereignis/Preview weiter; Investment-Steuerinformation muss bewegungsneutral bleiben | Parser-Quelltest und V10-Vorschautest; installierter Pin ist weiterhin unverändert, deshalb mit dessen Wheel noch nicht integriert |

Abnahmeprüfung des konkreten Investmentbelegs, Wiederimport/Steuerbeleg in
beiden Reihenfolgen mit Saldenvergleich sowie unabhängiges Review der
Buchungs-/Dublettenlogik bleiben offen, bis die fehlenden Originale verfügbar
sind. Es wurde kein Commit erstellt.

## Historischer Pin nach Merge der Parserkorrektur – 7. November 2026

PR #68 und der darauf gestapelte PR #70 wurden gemergt. V10 installiert jetzt
den Parser aus Main-Commit `074c3404d08e082c5f9b2a987ed302cfcf929f13`;
`requirements-parser.txt` pinnt genau diesen Commit. Das Wheel bleibt Version
0.7.0, API 0.6 und Schema 1.6.0. Die lokale `.venv` wurde aus diesem Pin neu
installiert; `direct_url.json` bestätigt den Commit. Der Investment-
Ausschüttungsvorschautest und alle 52 Tests aus `test_import_workflow.py`
bestanden mit dem installierten Wheel. Die vollständige V10-Suite bestand mit
185 Tests; Ruff `src tests` und `git diff --check` bestanden. Der zuvor
beschriebene Testlauf gegen den alten Pin ist historische Evidenz und kein
aktueller Installationsstand.

## Historische lokale Installation des Parservertrags 0.8.1 – 9. November 2026

Für die lokale V10-Integration wurde das Wheel aus dem ParserLab installiert:

- Datei: `C:\Users\chris\Desktop\programming\PortmanParserLab\portman-parsers\dist\portman_parsers-0.8.1-py3-none-any.whl`
- SHA-256: `ba4879b3897df93568de01fbe93e76f8d3d52acfe96d857829668565ec068ece`
- Paket/API/Schema: `0.8.1` / `0.7` / `1.7.0`
- lokaler Pin: `requirements-parser-local.txt` bindet genau diese Wheel-Datei;
  es wird keine editable Installation verwendet.

Der Installationsnachweis in der V10-`.venv` erfolgt über `direct_url.json`,
den dort verzeichneten Wheel-SHA-256 und die drei Versionswerte. `requirements-parser.txt`
bleibt auf dem Remote-Commit `074c3404d08e082c5f9b2a987ed302cfcf929f13` (0.7.0),
weil die Wheel-Metadaten keinen Quellcommit ausweisen. Eine portable Remote-Freigabe
braucht zuerst die Veröffentlichung und Verifikation des Quellcommits und danach
einen aktualisierten Remote-Pin.

## Historischer lokaler Parser-Pin 0.8.5 – 9. November 2026

Der lokale V10-Pin wurde inzwischen auf das im ParserLab gebaute Wheel 0.8.5 gesetzt. Diese lokale Installation ersetzt nicht den portablen Remote-Pin.

- Wheel: `C:\Users\chris\Desktop\programming\PortmanParserLab\portman-parsers\dist\portman_parsers-0.8.5-py3-none-any.whl`
- SHA-256: `205e8275fa1736497218889800f9af082735b356da2f6ceecd4491960d46aa6d`
- Paket/API/Schema: `0.8.5` / `0.7` / `1.7.0`
- `requirements-parser-local.txt` verweist auf genau dieses Wheel; V10-`.venv` meldet denselben Pfad und SHA-256 in `direct_url.json`.
- Gegen dieses Wheel bestanden die zwei synthetischen Baader-Zweitbelegtests (Verknüpfung nur nach ausdrücklicher Entscheidung; keine eigenständige Buchung) sowie die V10-24-Steuerteilmenge: `tests/test_tax_store.py tests/test_import_workflow.py -k "tax or exemption"` (17 Tests).
- Synthetischer comdirect-Kauf mit `default_registry()`/`registry.parse`: Handler `user.comdirect-ertraege/wertpapierkauf` erkannt; Ergebnis enthält `events.exchange_rates=()` und `SecurityTrade.exchange_rate=NOT_FOUND` (Währungen sind nicht eindeutig belegt). Damit ist der V10-40-Parserbedarf im 0.8.5-Wheel weiterhin offen; V10 errät daraus kein Währungspaar.
- Lokaler ParserLab-Quellstand des Wheel-Builds: Branch `codex/parser-pdf-lab`, Commit `e9dcc47094b52f7256738e2891ce4689e9553f8d` (0.8.5). Er baut auf dem Remote-Branch-Commit `614fd41d47ac1d657ad6d1d633788fed4383d9c7` (0.8.3) auf; dazwischen liegen die Commits 0.8.4 und 0.8.5. Read-only-Abgleich aller von GitHub angekündigten Refs am 9. November 2026: `main` ist `074c3404d08e082c5f9b2a987ed302cfcf929f13` (0.7.0), `codex/parser-pdf-lab` ist `614fd41...` (0.8.3), und der lokale 0.8.5-Commit `e9dcc47...` ist in keinem angekündigten Ref enthalten. `requirements-parser.txt` bleibt deshalb reproduzierbar beim Remote-Commit 0.7.0; für 0.8.5 muss der Quellstand erst auf einen Remote-Ref veröffentlicht werden.

Parserquellcode wurde im V10-Auftrag nicht geändert.


## Historischer lokaler Parser-Pin 0.8.6 – 9. November 2026

Der lokale V10-Pin zeigt auf das ParserLab-Wheel 0.8.6. Die globale Python-Installation kann editierbar auf ParserLab zeigen; für V10-Prüfungen ist deshalb ausdrücklich die virtuelle Umgebung `.venv` zu verwenden. `direct_url.json` in dieser Umgebung bestätigt das konkrete Wheel. Der portable Pin `requirements-parser.txt` bleibt auf dem veröffentlichten Commit 0.7.0 und wird hiervon nicht geändert.

- Wheel: `C:\Users\chris\Desktop\programming\PortmanParserLab\portman-parsers\dist\portman_parsers-0.8.6-py3-none-any.whl`
- SHA-256 des Wheels und der installierten `.venv`-Distribution: `c4aa8c3d131a9295f6dd8930a96c77cbbe72cbc43ef95a809240fcb1b1798f2c`
- Paket/API/Schema aus V10-`.venv`: `0.8.6` / `0.8` / `1.8.0`
- ParserLab-Quellcommit: `0b4f248` (Änderungen ausschließlich im ParserLab-Repository).
- V10-Adapter reicht feldbezogene `tax_year`, `accrual_date` und `exemption_order_used`-Evidence-IDs in Vorschaukomponenten und deren Belegliste durch. Die Freistellungsverbrauchskomponente verweist auf die Belege für Betrag, Steuerjahr und Zuflussdatum.
- V10-Prüfung mit `.venv\Scripts\python.exe -m pytest tests/test_import_workflow.py tests/test_tax_store.py -p no:cacheprovider --basetemp="C:\Users\chris\AppData\Local\Temp\opencode\pt-v10-core-final2" -q`: 115 Tests und 31 Subtests bestanden.
- Die synthetischen Fälle verwenden die explizite Bezeichnung `Verbrauch des Freistellungsauftrags`; eine bloße Zeile `Freistellungsauftrag EUR …` wird nicht als tatsächlicher Verbrauch übernommen.

## Vorheriger lokaler Parser-Pin 0.8.8 – 9. November 2026

Nach dem ParserLab-Commit `48e409e` wurde das Wheel 0.8.8 lokal für V10 gebaut und installiert. Der lokale Pin ist reproduzierbar; der portable Pin `requirements-parser.txt` auf den veröffentlichten Stand 0.7.0 bleibt unverändert.

- Wheel: `C:\Users\chris\Desktop\programming\PortmanParserLab\portman-parsers\dist\portman_parsers-0.8.8-py3-none-any.whl`
- SHA-256 (Wheel und V10-`.venv` `direct_url.json`): `0eadb036c97229d357bb2704dcc8850fbfd0b30d8ba5e099289982efc6a5431f`
- Paket/API/Schema aus V10-`.venv`: `0.8.8` / `0.10` / `1.10.0`
- Lokaler reproduzierbarer Pin: `requirements-parser-local.txt`; Installation nicht-editierbar in `.venv`.
- Gegen das Wheel bestanden: `.venv\Scripts\python.exe -m pytest tests/test_import_workflow.py tests/test_tax_store.py -p no:cacheprovider --basetemp="C:\Users\chris\AppData\Local\Temp\opencode\pt-v10-parser088b" -q` — 119 Tests und 31 Subtests.
- ParserLab-Commit des Wheels: `48e409e` (ParserLab-Änderungen separat committet).


## Parservertrag Depotwerte 0.8.9 – 10. November 2026

Ergebnis-Schema 1.11.0 führt explizite Währungen für Marktwert, Kaufwert, Gewinn/Verlust und Stückzinsen ein; die ältere allgemeine `currency` bleibt kompatibel. Feldzugeordnete Fundstellenbündel werden über JSON transportiert. Parservertragssuite: 341 Tests bestanden. V10-End-to-Endtest bestätigt alle vier Werte samt Währungen und Fundstellen in Vorschau und `get_depot_holdings()`; vier gezielte V10-Tests und Ruff bestanden.

## Parservertrag und V10-97 – 10. November 2026

Parserauftrag 4.12/4.13 wurde umgesetzt. Wheel `portman_parsers-0.8.10-py3-none-any.whl`, API `0.10`, Ergebnisschema `1.11.0`; SHA-256 `00ed879042e190df0d05edb4aa10687cb424200d95e7297d5d26e8d0908fefac`. Die V10-`.venv` bindet exakt dieses Wheel laut `direct_url.json`. ParserLab-Suite: 352 Tests bestanden; Ruff sauber.

V10-97 berücksichtigt Referenz- und strukturierten Zweck-/Gegenpartei-Textvergleich bei exaktem Konto-, Währungs-, Betrags- und Buchungstag. Textnormalisierung: NFKC, Leerzeichen zusammenfassen, Ränder trimmen und `casefold`. Unterschiedliche bekannte Angaben heben den Dublettenhinweis auf; fehlende Angaben bleiben unbestimmt. Abweichende Buchungstage und Zweitbelegzuordnung zwischen Report und Handels-/Ertragsbeleg behalten die bisherige Prüfung.

V10-Prüfung: `tests/test_import_workflow.py` — 116 Tests und 31 Subtests bestanden; Ruff für Importworkflow und Regressionen sauber. Unabhängige Prüfung der Dubletten-/Buchungslogik und Nutzerprüfung sind noch offen. Der portable Parserpin `requirements-parser.txt` bleibt auf 0.7.0.

## Parserauftrag 4.14 – lokales Wheel 0.8.11

Das Wheel `portman_parsers-0.8.11-py3-none-any.whl` wurde aus Parsercommit
`52cf35a` gebaut und in der V10-`.venv` installiert. `direct_url.json`
bestätigt den lokalen Wheelpfad; SHA-256
`0bd51bda9b6b23783ed56bc3cd7294396232328cf15da4eb33df1edd9f21940b`.
Paket/API/Schema: `0.8.11` / `0.10` / `1.11.0`. Die installierte Version wurde
direkt aus der V10-Umgebung importiert. ParserSuite mit dem installierten
Wheel: 357 bestanden; Ruff und `git diff --check` sauber. Abschnitt 4.14
ergänzt Konten-, Buchungsart- und Datumsartvergleich sowie strukturierte
Referenz-/Textfelder für die benannten Finanzreportzeilen.


## Parser 0.10.0 – Abschnittsvertrag und lokaler Vergleich (10. November 2026)

Das lokale Wheel `portman_parsers-0.10.0-py3-none-any.whl` (SHA-256 `2b95903f084d0b00a40dda0a94ff2a32cdce6756d0ae110555694ec3c9a7f290`) ist in der V10-`.venv` installiert; Paket/API/Schema: 0.10.0 / 0.12 / 1.13.0. Im ParserLab bestehen 372 Tests; Ruff für die geänderten API-/Registry-Dateien besteht. Der lokale Referenzbestand mit 238 PDFs ergab 0 Verschlechterungen und 89 Verbesserungen gegenüber 0.9.1. Jahreskennzahlen sind für diesen Vergleich nicht berichtet, da die temporären Prüfkopien hashbasiert umbenannt wurden. Parserbericht und Hash→Pfad-Zuordnung bleiben lokal unter `data/parser-corpus/` und sind nicht einzuchecken. `scripts/Run-Checks.ps1` führt den Vergleich vor der V10-Suite als Update-Sperre aus.

Der Parserabschnittsvertrag vereinheitlicht doppelte Kontoidentitäten, erzeugt `AccountSection`, verknüpft Geldbewegungen, meldet Saldenabweichungen und unterstützt zeilenbezogene `SECTION_UNCONSUMED_AMOUNT`-Meldungen. Die Handler-Fangstelle greift ausschließlich bei `ParserHandlerError`; fachliche Validierungsfehler bleiben sichtbar. Originaldaten wurden nicht ins Repository übernommen.

## Parser 0.10.1 – Installation in V10 (11. November 2026)

Das lokal gegen 238 Reports geprüfte Wheel `portman_parsers-0.10.1-py3-none-any.whl` ist in der V10-`.venv` installiert und in `requirements-parser-local.txt` gepinnt. SHA-256: `c2f38b429ad62bd4b2ac046e1dcd11643be175cbc3d547fa2f818e6ff54d66e0`. Importprüfung aus `site-packages` bestätigt Paket 0.10.1, API 0.12 und Schema 1.13.0; `direct_url.json` bestätigt den Wheelpfad.


## Parserauftrag 4.17 – Wheel 0.10.2 (11. November 2026)

Das Wheel `portman_parsers-0.10.2-py3-none-any.whl` wurde gebaut und in die
V10-`.venv` installiert; `requirements-parser-local.txt` pinnt genau dieses
Wheel. Importprüfung bestätigt Paket 0.10.2, API 0.12 und Schema 1.13.0.

Der lokale Korpusvergleich wurde gegen dieselben 238 Reports und Basis 0.9.1
ausgeführt. Ergebnis mit Jahresgruppen und Gate-Kennzahlen ist lokal unter
`data/parser-corpus/4.17-0.10.2.json` gespeichert; die lokale Hash-Pfad-Karte
bleibt gitignoriert.
