# Parser- und Formatmatrix

## Deka D5 – Ertragsabrechnung im Depot-Tagesauszug (13.12.2026)

Neuer Handler `user.deka-quartalsbericht/ertragsabrechnung` (IMPLEMENTED, Deka-Plugin 1.5): 115 Handler
(92 IMPLEMENTED, 20 PARTIAL, drei METADATA_ONLY). Depot-Tagesauszüge mit „Ertragsausschüttung / Kauf aus Ertrag“
liefern je Unterdepot Ausschüttung (brutto, mit verrechneten Steuern als `TOTAL_WITHHOLDING`) und Wiederanlage
(Stücke, Kurs, Wiederanlagebetrag, Auftragsnummer) mit derselben Vorgangskennung wie der Quartalsbericht.
Tagesauszüge ohne Ertragsblock bleiben `depottagesauszug_information`.

## Ergänzung 0.63.0 – weitere Informationsbelege (13.12.2026)

25 zusätzliche Handler sowie aktivierte Renault-Umsatzübersicht: zusammen
114 Handler (91 IMPLEMENTED, 20 PARTIAL, drei METADATA_ONLY). Informationsbelege
bei comdirect, Baader, ING, Deka, FNZ, Bank of Scotland und pbb werden anhand von
Bankmerkmal und genauem Belegtext unterschieden. Fondsfusionen und
Ausführungsbestätigungen erzeugen keine zusätzliche Handelsbuchung. Neue
finanzielle Informationsklassen liefern noch keine Betrags-/Bestandsauswertung.
Briefmonat und Jahr können als `document_year` mit Originalfundstelle geliefert
werden. Deutsche Monatsnamen mit unmittelbar folgendem Jahr werden gelesen;
FNZ-Briefdaten werden vor der Anrede gesucht, damit Fristen im Brieftext nicht
zum Dokumentdatum werden. Vollständige Paket-Suite: 813 Tests bestanden.

## Ergänzung 0.63.0 – Dokumentablage (12.12.2026)

Ergänzung 13.12.2026, weitere Datumsvarianten: Baader-Anschaffungskostenhinweis verknüpft
seinen vorhandenen Vorgangstag explizit mit Evidence; keine neue Stück-/Geldwirkung.
Der vollständige Informationsberichtszeitraum liegt unter `period`, das einzelne Ende unter
`report_date`; ein Jahreswechsel ist damit kein künstlicher Konflikt zweier Dokumentjahre.
comdirect-Kauf-/Verkaufsbelege einschließlich PP-Variante liefern einen ausdrücklich
beschrifteten und eindeutigen Dokumentdatumsbeleg. Er ersetzt weder fehlenden Handelstag
noch Valuta. Älteres Kosten-Kopfdatum ohne Uhrzeit braucht passenden datierten Seitenfuß.
Alle vier konkret benannten Originalbelege vollständig zugeordnet; 749 Parser-Tests bestanden.

Ergänzung 13.12.2026: FNZ `depotbestand_information` erkennt die gedruckte
Depotbestandsübersicht anhand Bank und datiertem Uhrzeitkopf. PARTIAL: keine
Bestandswerte/Snapshots, ausdrücklich keine Ableitung des Stichtags aus einzelnen
Kursdaten. Plugin FNZ 2.8, 89 Handler (75 IMPLEMENTED, zehn PARTIAL, vier METADATA_ONLY).
ING-Order-Löschungsmitteilung am erneut genannten Original unverändert als 2025 erkannt.

Ergänzung 0.64.0 (14.12.2026): Renault-Steuerbescheinigung (ab Kalenderjahr 2020) und
Bank-of-Scotland-Steuerbescheinigung sind IMPLEMENTED und liefern Jahressummen laut Bank aus eindeutiger
Zeilenlage; Spaltenlage (Renault bis 2019) ohne Werte mit Hinweis `TAX_CERTIFICATE_LAYOUT_UNSUPPORTED`.
Zusätzliche Titelvarianten: ING „Verlustverrechnung / Steuerverprobung“, Baader „Verlängerung der
Angebotsfrist zum Übernahmeangebot“. Die Tabelle unten ist ein älterer Stand.

Frühere Ergänzung: Renault-Steuerbescheinigung mit getrenntem Dokumentdatum/Steuerjahr
(PARTIAL, keine Beträge), ING-Bargeld-Aktivierung und Order-Löschungsmitteilung als
reine Information, ING-Entgeltaufstellung (PARTIAL), Deka-Vertragsbedingungen sowie
belegtes Kopfdatum beim pbb-Einlagensicherungsanschreiben. Kein erfundenes Jahr bei
undatierten Vertragsbedingungen, keine Buchung einer Orderlöschung.
Textvorbereitung 7.3.4 trennt Seiten- und Zeilendiagnosen: seitenweite Warnungen
bleiben erhalten, werden jedoch nur an tatsächlich betroffene Textblöcke weitergegeben.
Fehler in der konkreten Datumszeile bleiben prüfpflichtig. 88 Handler: 75 IMPLEMENTED,
neun PARTIAL, vier METADATA_ONLY. Gesamte Paket-Suite 738 Tests bestanden.
Zusätzliche PDF-Leerzeichen innerhalb des pbb-Kopfdatums sind abgedeckt; die
Kalenderprüfung und Prüfung widersprüchlicher Datumsangaben bleiben erhalten.

Letzter Stand: Baader-Wertpapier-Avis/Übernahmeangebot und comdirect-Verwahrentgelt
Xetra Gold ergänzen die Informationszuordnung (`PARTIAL`, keine Betrags-/Buchungsableitung).
Beim Avis wird nur der Kopfbereich vor dem Angebotstitel für das Dokumentdatum verwendet;
Annahmefrist und jahresübergreifender Ausübungszeitraum ersetzen es nicht. Deka-AGB-/
Preisinformationen liefern ein explizit verknüpftes Wirksamkeitsdatum statt eines erfundenen
Ausstellungsdatums. comdirect „Ordentliche Hauptversammlung“ und semantischer Zuflussbeleg
der Ertragsthesaurierung ergänzt. 84 Handler: 72 IMPLEMENTED, sieben PARTIAL, fünf
METADATA_ONLY. Gesamte Paket-Suite: 721 Tests bestanden. Drei konkret benannte Krypto-PDFs
haben weder mit pypdf noch mit PDFium auslesbaren Text; keine Parserzuordnung ohne OCR
oder manuelle Eingabe. OCR bleibt außerhalb der implementierten Textparser.

Weitere Ergänzung: FNZ-Kosteninformation (Ex-post aggregiert), FNZ-Erträgnisaufstellung,
ING-Verlustverrechnungs-Zusatzbeleg und Baader-Rechnungsabschluss/Zinsstaffel liefern
Zuordnung und benannten Stichtag/Zeitraum (`PARTIAL`, keine Auswertung von Beträgen oder
Buchungswirkung). ING-Hauptversammlungsmitteilungen liefern ihren Veranstaltungstermin
als MEETING_INFORMATION ohne Geld-/Stückbewegung (`IMPLEMENTED`). Erkennung verlangt
jeweils Bank und konkrete Titelmerkmale; Datumsangaben werden nur aus den zugehörigen
Datums-/Zeitraumrollen der ersten Seite übernommen. Ungültige, widersprüchliche oder
fehlende Angaben bleiben unbekannt. Die bisherige FNZ-Vorabpauschalen-Verarbeitung
innerhalb von Erträgnisaufstellungen hat Vorrang. Aktueller Stand: 81 Handler,
71 IMPLEMENTED, fünf PARTIAL, fünf METADATA_ONLY; gesamte Suite 714 Tests bestanden.

Diese Ergänzung beschreibt den neuen Arbeitsstand; ältere Versions-/Freigabeangaben weiter unten sind historisch.

| Handler | Stand | Gelieferte Daten und Grenze |
|---|---|---|
| comdirect `hauptversammlung` | IMPLEMENTED | Eigener Dokumenttyp, expliziter Veranstaltungstermin als MEETING_INFORMATION und Evidence; keine Geld-/Stückbewegung, kein daraus abgeleitetes Ausstellungsdatum |
| comdirect `jahressteuerbescheinigung` | PARTIAL | Dokumentdatum und Kalender-/Steuerjahr getrennt mit Evidence; keine Jahressummen oder Steuerbeträge, expliziter Warnhinweis |
| FNZ `kontoauszug` | IMPLEMENTED, Layout erweitert | IBAN-Gruppen und Salden-Euro-/Centteile dürfen auf getrennten Zeilen stehen; Originalfundstellen und Saldenabgleich bleiben erhalten |
| FNZ `umsatzabrechnung` | IMPLEMENTED, Evidence ergänzt | Eigene semantische Datumsfundstelle und event_date_evidence_ids für das bereits gelesene Buchungsdatum; keine Änderung an Buchungsbeträgen |
| comdirect `kosteninformation_mifid_ii` | IMPLEMENTED, Dokumentdatum ergänzt | Datierter Uhrzeitkopf als Ausstellungsdatum; Seitenfußdaten auf Widersprüche prüfen; keine Änderung der bisherigen Kostenbeträge/Geldwirkung |
| comdirect Finanzreport `finanzreport` | IMPLEMENTED, Evidence ergänzt | Explizite report_date-Evidence auch ohne Depot-Snapshot; vorhandene Stichtagswahl bleibt erhalten |

Folgeprüfung derselben Version: 698 Parser-Tests bestanden. Acht weitere Originalbelege ausschließlich lesend geprüft:
drei Steuermitteilungen einschließlich Storno mit Steuerjahr 2017, Finanzreport mit internem Berichtsdatum 2015
sowie vier Kosteninformationen (zweimal 2019, zweimal 2026). Der Sortierer wertet dabei auch ausdrücklich verknüpfte
Steuerjahresbelege eines TaxEvent aus. Jahres-/Datumszuordnung verändert keine Storno- oder Buchungswirkung.

Synthetische positive/negative Tests und gesamte Paket-Suite (691 Tests) bestanden. Sechs ausdrücklich benannte
Originalbelege ausschließlich lesend auf Erkennung/Jahreszuordnung geprüft. Dies ist keine Freigabe sämtlicher
historischer Varianten. V10 verwendet lokal eine editable Installation 0.63.0; der bisherige Git-Release-Pin wird
erst mit einem veröffentlichten Commit aktualisierbar.

Stand: 9. November 2026
Repository/Arbeitszweig/Ausgangscommit: `portman-parsers`, `codex/parser-pdf-lab`, `d12cc18`
Paket/API/Ergebnisschema: `0.8.8` / `0.10` / `1.10.0`

## Versionsabgleich und Aussagegrenze

V10s dokumentierter Pin zeigt auf Paket `0.7.0`, API `0.6`, Schema `1.6.0`, Commit `074c3404d08e082c5f9b2a987ed302cfcf929f13`. Dieser Parsercheckout ist jünger und auf dem Arbeitsbranch `codex/parser-pdf-lab`; er enthält mindestens die danach vorgenommenen Änderungen bis `e32e272`. Der Auftrag ändert weder V10-Pin noch V10-Freigaben. Eine Paketfreigabe für V10 braucht einen separaten Versions-/Installationsabgleich.

Die aktuelle Registry hat 42 Handler: 35 mit `IMPLEMENTED`, sieben `METADATA_ONLY`. „Ausführbar“ bedeutet hier Registry-Implementierung und synthetische Tests, nicht geprüfte Abdeckung aller Originalbelege oder Layoutversionen einer Bank. Die im Folgenden genannten positiven und negativen Fälle sind synthetisch, soweit nicht ausdrücklich anders vermerkt. In dieser Bestandsaufnahme wurden keine realen Belege ausgewertet.

`FinancialEvent` liefert je nach Handler Geld-/Wertpapierbewegungen, Steuer-/Kostenereignisse, Wertpapiergeschäfte, Referenzen und Belegfundstellen. Depot-Snapshotpositionen liefern zusätzlich belegte Verwahrart sowie bei comdirect Kaufwert, Gewinn/Verlust und ausdrücklich ausgewiesene Stückzinsen mit Fundstellen. Das comdirect-Finanzreportlayout 2017 mit WKN auf eigener Zeile ist synthetisch abgedeckt; unbekannte Depotlayouts werden gemeldet.

### comdirect-Finanzreport: geprüfte Muster und Formatgrenze

Die Bezeichnung `IMPLEMENTED` für `finanzreport` gilt nur für die jeweils
nachgewiesenen Textmuster. Die historischen Regressionen sind synthetische
Texte, keine aus Original-PDFs extrahierten Seiten. Sie prüfen Parserverhalten
nach der Textextraktion, nicht die Stabilität gegenüber abweichender PDF-
Codierung, Spaltenpositionen, Seitenumbrüchen oder jeder Jahrgangsvariante.

| Regressionstest | Nachgewiesenes Muster | Aussagegrenze |
|---|---|---|
| `tests/unit/test_comdirect_historical_finanzreport.py` | Konto-/IBAN-Zuordnung historischer Reports; 2007 mit Kontonummer, BLZ und Kopf-IBAN; getrennte und komprimierte Buchungs-/Depotzeilen; 2013-Tabellenspalten und wiederholte Seitenköpfe; 2017 kompakter Dispositionskredit | Belegt nur die jeweils im Test festgelegte Textreihenfolge und die geprüften Negativfälle, nicht alle historischen Finanzreports oder PDF-Extraktionen |
| `tests/unit/test_comdirect_finanzreport_v10.py` | Synthetische 2015-Buchungen mit Betrag am Zweckzeilenende, Trennung unvollständiger Buchungen, Name/WKN/ISIN und eng formatierte Referenz | Keine Aussage zu abweichenden 2015-Dokumenten, weiteren Kontoabschnitten oder anderen Wertpapier-/Referenzlayouts |
| `tests/unit/test_comdirect_finanzreport_2017.py` | Synthetische 2017-Depotposition mit alleinstehender WKN und Wertzeile, Depotübersicht und unbekanntem Depotlayout | Keine allgemeine Freigabe des Jahrgangs 2017; nicht beschriebene Positionsvarianten bleiben ungeprüft |

Nicht durch diese Nachweise abgedeckt sind beliebige Jahrgänge und Konto-/Depotvarianten,
anders angeordnete oder fehlende Spalten, PDF-Text-Reihenfolgen, die von den
Fixtures abweichen, beschädigte/fehlende Glyphen sowie nicht getestete
Seitenumbrüche. `IMPLEMENTED` ist deshalb keine Zusage, dass jeder historische
comdirect-Finanzreport erkannt oder vollständig geparst wird. Für eine konkrete
zusätzliche Layoutfreigabe ist eine eigene synthetische oder datenschutzgerecht
bereinigte Regression samt Positiv- und Negativfall erforderlich; echte
Kontodaten und Originalbelege gehören nicht in das Repository.

**Confidence-Lesart:** `IMPLEMENTED` bedeutet, dass ein Handler ausführbar und mit mindestens synthetischen Fällen getestet ist; das ist mittlere Sicherheit nur für die genannten Fälle, keine Layoutfreigabe. Eine konkret dokumentierte Varianten-/Regressionstestfamilie erhöht die Sicherheit für genau diese Variante, nicht für andere Bankbelege. `METADATA_ONLY` hat keine Extraktionssicherheit. Für keine Variante liegt in dieser Bestandsaufnahme ein echter Belegnachweis vor; daher wird keine allgemeine hohe Formatqualität behauptet. Die Registry liefert Erkennung mit `Detection.confidence`; das ist keine Confidence der extrahierten Buchungswerte.

## Handlerübersicht

## §5.1 – Variantenbefund ING, Baader, Deka und FNZ

Der folgende Befund trennt vorhandene synthetische Nachweise von offenen
Layoutentscheidungen. Er ist keine pauschale Freigabe für beliebige Bank-PDFs.

| Quelle / Handler | Positiv nachgewiesene synthetische Fälle | Negative bzw. Unsicherheitsfälle | Nächster offener Auswahlpunkt |
|---|---|---|---|
| ING | Verkauf, Vorabpauschale, Steuererstattung, Dividendengutschrift mit Wiederanlage, Kauf sowie Depotauszug mit Summen-/Stückzahlabgleich (`tests/unit/test_ing.py`) | Nicht abstimmende Steuerkomponenten und Positionssumme werden abgewiesen; abweichende FX-Zwischensumme bleibt als Issue sichtbar | Für zusätzliche reale Layouts konkretes Dokument und Variante auswählen; aktuelle Nachweise stammen aus synthetischen Fixtures |
| Baader | Wertpapierabrechnung Kauf/Verkauf, Dividendenstorno, Vorabpauschale, Übertrag und Quartalsaufstellung (`tests/unit/test_baader.py`) | Kryptoabrechnung wird nicht erkannt; unbestätigtes Storno und nicht abstimmbare Steuerkomponenten werden abgewiesen | V10-31 ist auf Wertpapierabrechnung als Zweitbeleg beschränkt; kein weiteres Layout ohne Einzelauswahl |
| Deka | Quartalsbericht mit Positionen/Umsätzen, Ausschüttung und Wiederanlage, mehrseitiger Umsatzblock (`tests/unit/test_deka.py`) | Abweichender Übersichts-/Positionswert wird abgewiesen; fehlende Stückzahl bleibt UNKNOWN mit Hinweis, erzeugt keine erfundene Bewegung | Konkrete zusätzliche Berichtsversion/Layout auswählen; keine weiteren Varianten aus den Synthetikfällen ableiten |
| FNZ/finvesto | Umsatzabrechnung mit Ausschüttung, Wiederanlage und Kauf; Depotauszug; dokumentierter Fremdwährungs-Steuerfall (`tests/unit/test_fnz_finvesto.py`) | Unbekanntes Verrechnungskonto wird nicht erfunden; Transaktionsfundstellen und Buchungsdatum werden getrennt; unterschiedliche Wertpapiere werden nicht als mögliche Dublette gewertet | Die vorhandenen Tests belegen keine explizite Ablehnung eines abweichenden PDF-Layouts; dafür zuerst konkrete Variante/Belegklasse auswählen |

Die vorhandenen negativen Tests prüfen überwiegend fachliche Widersprüche und
Unsicherheit, nicht die Erkennung jeder nicht unterstützten PDF-Layoutversion.
Vor einer Ausweitung sind je gewählter Variante positive und negative
Layoutproben als bereinigte oder synthetische Regression festzulegen.

| Handler-ID | Plugin / Dokumenttyp | Implementierung und synthetisch geprüfte Variante | DTO-/Feldumfang und Fundstellen | Gegenpartei / Verwendungszweck | Status und bekannte Lücke |
|---|---|---|---|---|---|
| `quartalsaufstellung` | Baader / Quartalsaufstellung | `IMPLEMENTED`; synthetischer Quartals-Stichtag mit Positionen und Gesamtabgleich | `DepotSnapshot`, Positionen, Stückzahl, Kennung, Kurswert/Währung, Stichtag; Evidence je Belegfeld | Nicht als Buchungsereignis strukturiert | Synthetischer Summenabgleich; keine realen Layoutproben |
| `jahresdepotauszug` | Baader / Jahresdepotauszug | `IMPLEMENTED`; Registry-Handler, keine getrennte Jahreslayout-Goldenprobe gefunden | Snapshot-/Bestands-DTOs vorgesehen; Layoutdetails sind handlerseitig nicht unabhängig nachgewiesen | Nicht zutreffend | Ausführbar ist nicht gleich separat layoutgeprüft; Jahresvarianten offen |
| `dividende` | Baader / Dividendenabrechnung | `IMPLEMENTED`; synthetische Gutschrift und Storno-/Referenzbeziehung | `FinancialEvent`, erwartete Geldbewegung, Menge/Instrument, Steuerereignisse, Referenz und Evidence | Keine getrennten Felder | Stornoänderungen ohne vollständige Referenz werden zurückgewiesen; keine realen Proben |
| `vorabpauschale` | Baader / Vorabpauschale | `IMPLEMENTED`; synthetische Steuerabrechnung | Steuerdaten, mögliche erwartete Geldbewegung, Bestand/Instrumentdetails, Komponenten und Evidence | Keine getrennten Felder | Komponenten müssen zum belegten Gesamtbetrag passen; kein realer Belegnachweis |
| `depotuebertrag` | Baader / Depotein-/auslieferung | `IMPLEMENTED`; synthetischer Übertrag | `FinancialEvent` mit Mengenbewegung und Wertpapieridentität; keine synthetische Geldbewegung | Keine getrennten Felder | Nur dokumentierte Wertpapierwirkung; keine realen Proben |
| `wertpapierabrechnung` | Baader / Wertpapierabrechnung | `IMPLEMENTED`; synthetischer Kauf/Verkauf mit Gebühren, Steuer, Valuta, Referenz und Wiederholung | `BUY`/`SELL`, erwartete Cashbewegung, Stückbewegung, `SecurityTrade`, Datum, WKN/ISIN, Gebühren/Steuern, Evidence | Nicht im Schema bzw. Belegfall nicht strukturiert | Storno wird zurückgehalten; beschädigte echte PDFs und historische Layouts nicht geprüft. Dies ist die bereits vom Nutzer gewählte V10-31-Variante „Baader als Zweitbeleg“; daraus folgt keine breite V10-Freigabe. |
| `finanzreport` | comdirect / Finanzreport | `IMPLEMENTED`; die geprüften synthetischen Muster sind in „comdirect-Finanzreport: geprüfte Muster und Formatgrenze“ einzeln aufgeführt | `CASH_BOOKING` je Zeile, Salden und Depot-Snapshots; tatsächliche signierte Geldbewegung, Datum, Wertpapierkennung (WKN/ISIN laut Beleg), Name, Bankreferenz, Verwahrart sowie feldbezogene Evidence | Rohtext/Buchungsevidence kann Text enthalten; Gegenpartei/Zweck bleiben UNKNOWN ohne explizite Labels | Testnachweise gelten nur für Fixture-Textmuster, nicht als allgemeine Jahrgangs- oder PDF-Layoutfreigabe. Unvollständige Blöcke werden mit `INCOMPLETE_BOOKING` und Belegstelle getrennt; Gegenpartei/Zweck nicht aus Nachbarzeilen ableiten. |
| `umsatzabrechnung` | FNZ/finvesto / Umsatzabrechnung | `IMPLEMENTED`; synthetische Ausschüttungswiederanlage und Kauf, unbekanntes Settlementkonto, FX-Steuerabgleich | Finanzereignisse, Geld-/Mengenbewegungen, Komponenten und Belege; ein Wechselkurswert wird für Berechnungen genutzt, aber nicht als gerichtetes Währungspaar ausgegeben | Keine getrennten Felder | Fremdwährungsfälle mit Synthesedaten; Rate-Richtung/Pair ist im DTO nicht belegt. |
| `depotauszug` | FNZ/finvesto / Depotauszug | `IMPLEMENTED`; synthetische Depotposition, vertikale Zeilenvariante und Seitenbeleg | Depot-Snapshot, Positionen, Mengen/Kurswerte und Evidence | Nicht zutreffend | Nur getestete synthetische Layouts; keine realen Varianten |
| `generic` | Generischer Fallback / prüfpflichtiges Dokument | `METADATA_ONLY`; kein ausführbarer Parser | Kein Parserereignis | Nicht zutreffend | Keine Erkennung/Extraktion als freigegebener Handler |
| `dividendengutschrift` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische Dividendengutschrift | `DIVIDEND`, meist erwartete Geldbewegung, Steuerdetails, Identität/Referenz je Fall, Evidence | Keine getrennten Felder | Alias-/PP-Status ist nicht gleich tatsächlicher comdirect-Bankumsatz |
| `ertragsgutschrift` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische Ertragsgutschrift | `DIVIDEND`, erwartete Cashbewegung, Komponenten und Evidence | Keine getrennten Felder | Kein eigener realer Dokumentnachweis |
| `einloesung` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische Einlösung | `REDEMPTION`, erwartete Geld- und Mengenbewegung, Trade-/Identitätsdaten | Keine getrennten Felder | Kein eigener realer Dokumentnachweis |
| `investment_ausschuettung` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische Steuer-/Investmentinformation | `TAX_NOTICE` oder Aliasfall; steuerliche Details und Evidence | Nicht als Geldbuchung | Für alleinige Mengen-/Steuerfälle bleibt die Ereignisabgrenzung ein Risiko; keine Buchungsfreigabe |
| `dividende_steuer_inland` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische Steuerinformation | `TAX_NOTICE`, Steuerkomponenten und Evidence | Keine getrennten Felder | Bewegungsneutrale Steuerinformation |
| `vorabpauschale` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische Steuerinformation | `ADVANCE_TAX`/`TAX_NOTICE`, Steuerbasis/Verbrauch und Evidence | Keine getrennten Felder | Keine tatsächliche Geldbewegung allein aus Steuerwerten |
| `wertpapierkauf` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetischer Kauf | `BUY`, teils erwartete Cash-/Mengenbewegung, Tradefelder und Evidence | Keine getrennten Felder | Alias kann mit spezifischem comdirect-Handler überlappen; Auswahlregeln beachten |
| `wertpapierverkauf` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetischer Verkauf und Steuer-/Gebührenfälle | `SELL`, erwartete Geld-/Mengenbewegung, Kosten/Steuern, Evidence | Keine getrennten Felder | Ausführbar, aber nicht für V10-Übernahme freigegeben |
| `finanzreport` | Portfolio Performance / comdirect | `IMPLEMENTED`; synthetische signierte Reportzeilen/Dubletten | `CASH_BOOKING`/Reportereignisse und Snapshots, Evidence | Keine getrennten Felder | Alias nicht separat in V10 freigegeben; Reportstatus/Rücknahme prüfen |
| `kontoauszug` | Renault / Kontoauszug | `METADATA_ONLY` | Kein ausführbarer Parser | Nicht zutreffend | Keine Implementierung |
| `zinsmitteilung` | Renault / Zinsmitteilung | `METADATA_ONLY` | Kein ausführbarer Parser | Nicht zutreffend | Keine Implementierung |
| `steuerbescheinigung` | Renault / Jahressteuerbescheinigung | `METADATA_ONLY` | Kein ausführbarer Parser | Nicht zutreffend | Keine Implementierung |
| `freistellungsauftrag` | Renault / Freistellungsauftrag | `METADATA_ONLY` | Kein ausführbarer Parser | Nicht zutreffend | Keine Implementierung |
| `umsatzuebersicht` | Renault / Umsatzübersicht | `METADATA_ONLY` | Kein ausführbarer Parser | Nicht zutreffend | Keine Implementierung |
| `archiv` | Renault / Archivdokument | `METADATA_ONLY` | Kein ausführbarer Parser | Nicht zutreffend | Keine Implementierung |
| `kontoauszug` | Bank of Scotland / Kontoauszug | `IMPLEMENTED`; synthetisches Tagesgeld mit mehrseitigem, Festgeld- und explizit gelabeltem Feldfall | `CASH_BOOKING`, tatsächliche Geldbewegungen, Anfangs-/Endsaldo, Gebühren/Steuern, Kontokennung; Gegenpartei/Zweck und gerichteter Kurs nur mit explizitem Label bzw. `1 CUR = rate CUR`; Evidence je Feld aus derselben Buchungszeile | `Auftraggeber`/`Empfänger`/`Zahlungsempfänger`, `Verwendungszweck`/`Zahlungsreferenz` und explizite Rate; Mehrdeutigkeit erzeugt einen Hinweis und lässt das Feld unbekannt | Keine Ableitung aus freiem Beschreibungstext oder anderen Zeilen. Synthetischer Saldenabgleich; kein realer Kontoauszug. |
| `dividendengutschrift` | comdirect / Dividendengutschrift | `IMPLEMENTED`; synthetische Golden-/Spaced-Glyph-/Spaltenvarianten und Identitätsfälle | Tatsächliche Nettogutschrift bzw. Dokumentwirkung laut Beleg, Steuerdetails, Instrumentidentität/Referenz, Evidence | Kein strukturiertes Gegenpartei-/Zweckfeld | Sieben synthetische Kaufmengenfälle betreffen andere Handler; reale Layoutbreite nicht vollständig geprüft |
| `ertragsgutschrift` | comdirect / Ertragsgutschrift | `IMPLEMENTED`; synthetischer Golden-Fall | `DIVIDEND`, tatsächliche Nettogutschrift, Komponenten und Evidence | Keine getrennten Felder | Steuern nicht zusätzlich als Cashbewegung zählen |
| `einloesung` | comdirect / Einlösung | `IMPLEMENTED`; synthetischer Golden-Fall | `REDEMPTION`, Geld- und Mengenbewegung, Gebühren/Steuern, Referenz und Evidence | Keine getrennten Felder | Abgrenzung von Korrektur/Storno nötig |
| `kosteninformation_mifid_ii` | comdirect / MiFID-II-Kosteninformation | `IMPLEMENTED`; synthetischer PDF-Fall | Kosteninformation als `CostEvent`, saldenneutral, Evidence | Nicht zutreffend | Kein Buchungsvorgang |
| `investment_ausschuettung` | comdirect / Investment-Ausschüttung | `IMPLEMENTED`; synthetische Steuerinformation | Steuerdaten/Basis/Verbrauch, ohne daraus eine Bewegung zu erzeugen | Nicht zutreffend | Kein Buchungsvorgang; einzelne echte Layoutvarianten fehlen |
| `dividende_steuer_inland` | comdirect / inländische Dividendensteuer | `IMPLEMENTED`; synthetische Steuerinformation | `TAX_NOTICE`, Steuerdetails/Evidence | Keine getrennten Felder | Steuer-/Bemessungswerte bleiben ohne zusätzliche Cashbewegung |
| `vorabpauschale` | comdirect / Vorabpauschale | `IMPLEMENTED`; synthetischer Bescheid | `ADVANCE_TAX`, Berechnung/Steuerdetails/Evidence | Keine getrennten Felder | Steuerinformation, keine Buchung |
| `wertpapierkauf` | comdirect / Wertpapierkauf | `IMPLEMENTED`; synthetischer PDF-Fall, sieben Mengenfälle, mehrseitige und defekte Glyph-Varianten | `BUY`, tatsächliche/erwartete Settlementangabe, Wertpapiermenge, Markt-/Settlementwerte, Gebühren/Steuern, Referenz, Evidence | Texte stehen im Beleg-/Eventtext, nicht als Felder | Fremdwährungsrate teils nur ungerichteter Decimal; keine strukturierte FX-Angabe. Synthetische Layoutvarianten, echte Abdeckung begrenzt. |
| `wertpapierverkauf` | comdirect / Wertpapierverkauf | `IMPLEMENTED`; synthetischer PDF-Fall, Steuer-/Gebührenvarianten | `SELL`, Geld-/Mengenbewegung, Kosten/Steuern, Referenz, Evidence | Keine getrennten Felder | Siehe FX-Hinweis beim Kauf; historische Layouts nicht vollständig abgedeckt |
| `quartalsbericht` | Deka / Quartalsbericht/Jahresdepotauszug | `IMPLEMENTED`; synthetischer Snapshot, Ausschüttungs-/Wiederanlage- und Folgeblattvarianten | Depot-Snapshot/Positionen; Mengen, Kurswerte, Summenabgleich und Evidence | Nicht zutreffend | Synthetische Varianten; kein eigenständiger Jahresdepotauszug-Handler |
| `dividendengutschrift` | ING / Dividendengutschrift | `IMPLEMENTED`; synthetischer Regressionstest | `DIVIDEND`, erwartete/gedruckte Geldwerte, Steuern und Evidence | Keine getrennten Felder | Fremdwährungssubtotale werden abgeglichen; derzeit kein gerichtetes FX-DTO |
| `kauf` | ING / Wertpapierkauf | `IMPLEMENTED`; synthetischer Vertragstest | `BUY`, erwartete Geld-/Mengenbewegung, Gebühren/Steuern und Evidence | Keine getrennten Felder | V09-Regressionsfixturefamilie; keine reale Layoutabdeckung dokumentiert |
| `verkauf` | ING / Wertpapierverkauf | `IMPLEMENTED`; synthetischer Regressionstest | `SELL`, erwartete Geld-/Mengenbewegung, Gebühren/Steuern und Evidence | Keine getrennten Felder | Keine reale Layoutabdeckung dokumentiert |
| `vorabpauschale` | ING / Vorabpauschale | `IMPLEMENTED`; synthetische Komponentenkontrolle | Steuerdaten und mögliche Settlementangabe, Evidence | Keine getrennten Felder | Ungerechnete Steuerkomponenten werden zurückgewiesen |
| `steuerverrechnung` | ING / Steuerverrechnung | `IMPLEMENTED`; synthetischer Regressionstest | Steuer-/Cashwirkung und Evidence laut Beleg | Keine getrennten Felder | Keine strukturierte FX-Richtung |
| `jahresdepotauszug` | ING / Jahresdepotauszug | `IMPLEMENTED`; synthetischer Snapshotfall | Depotbestände/Identität, Stichtag und Evidence | Nicht zutreffend | Reale Layoutabdeckung nicht belegt |

## Feld- und Extraktionsbefund

- **Betrag/Währung/Datum:** fachliche DTOs nutzen `Decimal`, Währungscodes und getrennte Ereignis-/Handels-/Valutadaten. Handlers unterscheiden erwartete von tatsächlichen Geldbewegungen; Salden-/Snapshot-DTOs bleiben separat.
- **Gebühren/Steuern:** eigene Ereignis-/Komponententypen, teils mit Verknüpfung zur Geldbewegung. Vorhandene Prüfungen decken Abstimmung, Vorzeichen und Doppelzählungsrisiken für synthetische Fälle ab.
- **Instrument/Menge:** `SecurityMovement`, `SecurityTrade` und Snapshotpositionen; Erkennungslücken und Mehrdeutigkeiten bleiben bei mehreren Handlern als Issue oder unbekannter Wert sichtbar.
- **Wechselkurs:** `ExchangeRate` bindet positive exakte `Decimal`-Rate an Basis- und Kurswährung mit fester Richtung: `1 Basiswährung = Rate Kurswährung`. Rate-Datum und -Typ sind optional, Fundstellen erforderlich. Der Bank-of-Scotland-Parser befüllt dies nur bei explizit gedrucktem Paar und Richtung in der Buchungszeile. Alte `SecurityTrade.exchange_rate`-Werte bleiben getrennt.
- **Gegenpartei/Verwendungszweck:** `FinancialEvent` hat getrennte Rohtextfelder mit je eigener Evidence-Liste. Der Bank-of-Scotland-Parser liest nur die expliziten Labels `Auftraggeber`, `Empfänger`, `Zahlungsempfänger`, `Verwendungszweck` und `Zahlungsreferenz` in derselben Zeile. Mehrdeutigkeit bleibt unbekannt und erzeugt einen Hinweis. Kopf-/Fußzeilen, Nachbarzeilen, IBAN/BIC, Bankname und Vorgangstyp sind keine Ersatzquelle. Andere Handler bleiben unbekannt, bis sie separat geprüft/erweitert sind.
- **Status/Confidence:** Registry-`IMPLEMENTED` beschreibt Ausführbarkeit. Parser verwenden `Detection.confidence`, `IssueSeverity`, `MissingValue`, `CashStatus` und Ablehnungen, aber es gibt keine gemeinsame Qualitätsstufe, die eine V10-Übernahme oder generelle Layoutqualität bescheinigt.
- **Ergebnis-/Fehlerverhalten:** Bei unterstützten Eingaben liefern Parser ein `ParsedDocument`, ggf. mit `Issue`-Hinweisen; nicht unterstützte Pflichtstruktur wird je Handler abgelehnt. Dieses Verhalten ist handlerabhängig, es gibt keinen einheitlichen Teilresultatstatus. Beim Bank-of-Scotland-Parser wird das Buchungsvorzeichen zuerst über die Saldenlösung bestimmt; wenn sie nicht eindeutig ist, folgt eine Beschreibungsklassifikation. Eine Saldoabweichung wird als Fehler-Issue ausgegeben, aber die Heuristik selbst ist kein eigener Confidence-Wert.

## V10-31-Empfehlung und Auswahl

Für den ersten begrenzten V10-31-Kandidaten wurde bereits **Baader `wertpapierabrechnung` als Zweitbeleg für einen existierenden Kauf/Verkauf** ausgewählt. Der Parserhandler ist vorhanden und hat synthetische Kauf-/Verkaufs-, Gebühren-/Steuer-, Valuta-, Referenz-, Wiederholung- und Storno-Prüfungen. Die Auswahl ist eine Parserformat-Empfehlung für diese konkrete Handler-ID; sie erlaubt weder eigenständigen Baader-Cashimport noch pauschale Freigabe anderer Baader-Untertypen. Echte Baaderbelege und historische Layoutvarianten wurden nicht geprüft.

Vor einer V10-Integration müssen beide Repositories den Parserstand und die Paket-/API-/Schema-Version explizit abgleichen. V10s dokumentierter 0.7.0-Pin liegt hinter diesem aktuellen 0.8.8-Checkout (API 0.10, Schema 1.10.0). Der Parserauftrag nimmt keine Änderung an V10s Allowlist, Speicherung, Buchungswirkung oder Oberfläche vor.
