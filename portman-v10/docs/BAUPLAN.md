# Portman V10 – Bauplan 3.2: Schritt für Schritt

## Online-Kontoanbindung, 13.12.2026

Onlinebanking ist über `application/online_banking.py` Teil der Anwendungsschnittstelle.
Der Workflow bündelt Abrufjobs, profilbezogene Windows-Credentials und die ausdrücklich
angeforderte Vorschauerstellung. Native API-Daten werden ohne V09-Abhängigkeit in
inhaltsadressierte Abrufbelege und die vorhandenen Importkandidaten überführt.
Geldpositionen durchlaufen den bestehenden Commit-/Dubletten-/Rücknahmekern;
Salden bleiben Information, Depotbestände bestätigungspflichtige Stichtagsberichte.
PDF ist gegenüber Online-Umsätzen führend. Der spätere Wechsel von Online zu PDF
wird als rücknehmbarer Quellenbeitrag geführt, ohne zweite Geldbewegung.
Bedienung, Grenzen und Prüfstand stehen in [ONLINE_KONTOANBINDUNG.md](ONLINE_KONTOANBINDUNG.md).

Stand: 5. November 2026. Konsolidierter Architektur- und Umsetzungsentwurf; ersetzt die vorherigen Fassungen einschließlich abweichender Cache-Empfehlungen. Noch keine implementierte Anwendung.

## Ziel

Eine eigenständige, schlanke Portfolioverwaltung, unabhängig von V09. Zuerst korrekte Importe und überprüfbare Beträge, danach weitere Funktionen. Kleine Web-Testoberfläche, vollständig getrennte Applikationslogik, vorbereitet für Desktop und späteren Fernzugriff. Schnelles zeitliches Blättern ist ein Kernmerkmal.

## Verbindliche Entscheidungen

- V09 bleibt unverändert; keine automatische Komplettmigration.
- Parser ausschließlich aus portman-parsers; PDF Lab bleibt das separate Entwicklungs- und Prüfwerkzeug und ist keine Laufzeitabhängigkeit.
- Zwei Kontogrundtypen: Geldkonto und Bestandskonto. Darstellung als Giro, Tagesgeld, Festgeld, Verrechnungskonto, Depot oder Kryptokonto/Wallet.
- Eine wirtschaftliche Bewegung wird einmal erfasst; mehrere Dokumente können sie belegen oder ergänzen.
- Alle übernommenen Buchungen bleiben durchsuchbar, auch bei deaktivierten Konten.
- Vollständige Rücknahme einzelner, ausgewählter oder aller Importe gehört zum ersten Lieferumfang.
- Exakte Geld- und Mengenrechnung; fehlende Werte sind unbekannt und nicht null.
- Clean, lean, modern, professionell: wenige Ansichten, klare Aktionen, Details auf Anforderung.
- Zunächst keine Charts, Kurse, Renditen, Fundamentaldaten oder Analysebibliotheken.
- Vorberechneter Bestandsindex: dauerhaft gespeichert und im Speicher verfügbar. Er ist abgeleitet, keine zweite Buchungswahrheit.

## Schritt 1 – Eigenständiges Projekt und klare Modulgrenzen

Empfohlene Basis: Python und SQLite; konkrete Versionen nach Prüfung der Parserkompatibilität. Ein Projekt mit domain, application, infrastructure und Oberflächenadaptern. Keine Microservices, kein allgemeines Plugin-Framework, kein Event-Sourcing.

| Baustein | Aufgabe | Darf nicht enthalten |
|---|---|---|
| Fachkern | Buchungsregeln, exakte Arithmetik, Geld- und Mengenlogik | Qt, HTTP, SQL oder PDF-Extraktion |
| Applikationsschicht | Anwendungsfälle, Transaktionsgrenzen, Freigabe, Suche und Rücknahme koordinieren | Oberflächencode |
| Infrastruktur | SQLite, Dateien, Parseradapter, Bestandsindex-Persistenz | Bankspezifische Extraktionsregeln |
| Web-/Desktopoberfläche | Eingaben und Darstellung | Eigene Finanzregeln oder direkter SQL-Zugriff |

Fertig, wenn Kern und Applikationsschicht ohne Oberfläche importiert und getestet werden können.

## Schritt 2 – Schnittstellenvertrag zuerst festlegen

Eine kleine ApplicationService-Schnittstelle bedient lokale Aufrufe. Ein dünner HTTP-Adapter macht dieselben Anwendungsfälle für die Web-Testoberfläche erreichbar. Kein zweiter Finanzkern. Fachliche Aufrufe statt allgemeinem Tabellen-CRUD.

| Anwendungsfall | Eingabe | Ergebnis |
|---|---|---|
| Konten lesen/anlegen/ändern | Filter, Kontodaten, erwartete Revision bei Änderung | Kontodaten und neue Revision |
| Import starten / Job lesen / abbrechen | Dateien bzw. Inhaltsstreams, optionale Kontovorgabe / Job-ID | Job-ID, Fortschritt, Ergebnis |
| Importvorschau / Kandidat entscheiden | Import-ID / Kandidat, Entscheidung, Revision | Neu, vorhanden, Ergänzung, Konflikt oder Fehler |
| Import übernehmen | Import-ID, Vorschauversion, request_id | Übernahmebericht |
| Buchungen suchen / Details | Filter, Cursor / Vorgang-ID | Ergebnisseite / Positionen, Betragsdetails und Quellen |
| Dokument öffnen | Dokument-ID | Metadaten und Dateiinhalt, kein interner Serverpfad |
| Importhistorie | Filter, Cursor | Übernahmen und Status |
| Rücknahme vorschauen / ausführen | Importauswahl / Plan-ID, Version, Entscheidungen, request_id | Auswirkungen / Rücknahmebericht |
| Freistellungsauftrag pflegen / Steuerübersicht lesen | Steuerbezug, Steuerjahr, Betrag/Gültigkeit und erwartete Revision / Stichtag | Auftrag und Revision / genutzt, verfügbar, Quellenstand und Vollständigkeit |
| Kontenübersicht zum Stichtag | Datum, Kontoauswahl | Geldsalden und Mengenbestände mit gemeinsamer Datenrevision |

Die kombinierte Stichtagsabfrage vermeidet einen Netzwerkaufruf je Konto. Optionale Bereichsabfrage liefert benachbarte Stichtage für einen kleinen Oberflächen-Cache.

### Austauschregeln

- IDs als stabile opaque Strings. Namen, Ticker und Zeilennummern sind keine Identitäten.
- Geld als Dezimalstring plus Währung, Mengen als Dezimalstring plus Instrument-ID; keine JSON-Floats.
- Datum als ISO-Datum; Zeitpunkt mit Zeitzone. Buchungsdatum, Handelsdatum und Valuta werden nicht vermischt.
- Unbekannte Werte ausdrücklich kennzeichnen. Anzeigeprojektionen sind keine vollständigen Buchungsobjekte.
- Feste typisierte DTOs, verständliche Status- und Fehlercodes. Keine Qt-Objekte, SQL-Rows oder Parserobjekte im Vertrag.
- Stabile Sortierung mit ID als zweitem Schlüssel; seitenweise Ergebnisse und Cursor. Bei Datenänderung Cursorrevision prüfen bzw. Suche neu starten.
- Optimistische Revisionen schützen Vorschauen und manuelle Änderungen. Schnittstellenversion und Datenrevision sind unterschiedliche Begriffe.
- Übernahme und Rücknahme erhalten eine gespeicherte request_id. Wiederholung nach Timeout liefert denselben Abschluss, keine zweite Änderung.

Erste Fehlercodes: VALIDATION_ERROR, UNRESOLVED_ACCOUNT, POSSIBLE_DUPLICATE, SOURCE_CONFLICT, STALE_REVISION, DEPENDENCY_CONFLICT, NOT_FOUND, CANCELLED. Meldungen nennen Problem und mögliche nächste Aktion. Technische Details sind separat abrufbar.

Fertig, wenn eine Fake-Implementierung die geplanten Ansichten bedienen kann und Vertragstests Eingaben, Fehler, Dezimalwerte und Wiederholungen prüfen. Danach können Oberfläche und Kern unabhängig entwickelt werden.

## Schritt 3 – Datenmodell und exakte Zahlen festlegen

| Datenbereich | Inhalt |
|---|---|
| accounts | ID, Name, Geld-/Bestandskonto, Unterart, Kontowährung bei Geldkonten, Institut, aktiv, optional Referenzkonto |
| account_identifiers | Benötigte IBAN-/Konto-/Depotkennungen und ihr Kontext |
| instruments / instrument_identifiers | Name, Anlageart, ISIN/WKN, kontextbezogene Ticker-/Anbieter-/Netzwerkkennungen |
| events | Vorgangsart, Datumswerte, Originaltext, Status, Revision, Korrektur-/Stornobezug |
| postings | Geld- oder Mengenposition, Konto, Wert, Währung oder Instrument und Wirksamkeitsdatum |
| event_components | Gebühren, Steuern und Bruttowerte mit eindeutiger Bedeutung und Positionsbezug |
| documents / event_documents | Dateihash, Originalname, Ablagebezug; n:m-Zuordnung zu Vorgängen samt Quellenbezug |
| event_references | Bankreferenzen mit geprüftem Gültigkeitsbereich |
| import_batches / import_documents | Übernahmeeinheit, Status, Zeitpunkte, Parser-Version und verarbeitete Dokumente |
| import_changes | Typisierte Herkunft von Erstellungen, Ergänzungen und Verknüpfungen; nötige Vorher-Werte und unterstützende Quellen |
| operation_requests | Wiederholungsschutz und kompakter Abschlussbericht |
| fixed_term_details | Bei Bedarf Beginn, Fälligkeit und vereinbarter Zinssatz |
| balance_points / balance_index_state | Abgeleitete kumulierte Bestände an Änderungstagen und gemeinsame Datenrevision |
| tax_scopes / tax_scope_accounts | Gemeinsamer steuerlicher Bank-/Inhaberbezug mit zugeordneten Konten/Depots |
| exemption_orders | Steuerbezug, Steuerjahr, erteilter Betrag, Gültigkeit und Revision; frühere Änderungen erhalten |
| allowance_evidence | Verbrauch/Rest/Auftrag laut Beleg, Art Einzeländerung oder kumulierter Stand, Steuerjahr, fachlicher Stichtag, Quellen-/Importbezug |
| schema_migrations | Kontrollierte Schema-Versionen |

Geldposition: genau ein Betrag in einer Währung. Mengenposition: genau eine Menge eines Instruments. CHECK-Regeln verhindern unzulässige Mischformen. Fremdschlüssel sichern Bezüge; keine Löschkaskade vom Dokument auf gemeinsam belegte Vorgänge.

Beispiel Kauf: +‹n› Stück, ‹Betrag› Geldposition, ‹Betrag› Handelswert und ‹Betrag› Gebühr als Erklärung. Die Gebühr wird nicht nochmals abgezogen. Ausschüttung: ‹Betrag› Geldposition, ‹Betrag› brutto und ‹Betrag› Steuer als Erklärung. Spätere tatsächliche Steuerzahlung/-erstattung ist ein eigener verknüpfter Geldfluss.

Zahlenentscheidung vor der ersten Migration: Decimal im Kern, persistentes Format nach kurzem Genauigkeits-/Abfragetest. Integer plus Skalierung mit Überlaufprüfung oder kanonische Decimal-Speicherung mit exakter Such-/Summenlogik. Kein SQLite REAL. Referenztest umfasst Kryptomengen mit mindestens 18 Nachkommastellen und große Bestände. API-Dezimalstrings bleiben unabhängig vom internen Format stabil.

Depots benötigen kein künstliches Verrechnungskonto; Giro kann Referenzkonto sein. Mehrwährungsgeldbestände werden als Geldkonten je Währung geführt. Ein Instrument kann in mehreren Bestandskonten vorkommen. Eröffnungen sind explizite Buchungen; fehlende Anschaffungskosten sind unbekannt. Ursprüngliche Anschaffungstranchen müssen bei Übertrag erhalten bleiben; zusätzliche Lot-Tabelle nur soweit für das gewählte Kostenverfahren erforderlich.

Keine PDF-Blobs, Volltexte, Textkoordinaten oder vollständigen Parserdumps im Buchungskern. Originaldateien separat; Originalbuchungstext und Referenzen bleiben gespeichert. Keine frei anlegbaren Benutzerfelder.

Fertig, wenn Kauf, Ausschüttung, Geldtransfer und Depotübertrag eindeutig mit exakten Werten gespeichert und wieder gelesen werden können.

## Schritt 4 – Einen Parser anbinden und Vorschau erzeugen

Tatsächlich verfügbare portman-parsers-API und Paketversion prüfen. Mit einem freigegebenen comdirect-Dokumenttyp beginnen. Der Adapter übersetzt Strukturen und ergänzt keine Bankextraktion. Unvollständige Konto-/Instrumentzuordnung wird sichtbar zurückgehalten.

Der aktuell gepinnte Paketstand für die Adapterarbeit ist `portman-parsers`
0.7.0 auf gemergtem Main-Commit
`074c3404d08e082c5f9b2a987ed302cfcf929f13`. API 0.6 und Ergebnisschema 1.6.0
bleiben unverändert.

Die installierte Default-Registry des Pins enthält 19 ausführbare comdirect-Handler in drei Plugins. V10 führt sie über `registry.parse` und `validate_parsed_document` aus; Metadaten-Handler bleiben ausdrücklich „Parser noch nicht ausführbar“. Die folgende Matrix beschreibt Parserausführung/Vorschau, keine pauschale Produktivfreigabe:

| Dokumenttyp | Handler | V10-Unterstützung | Einschränkungen | Testnachweis |
|---|---|---|---|---|
| comdirect Wertpapierkauf | `user.comdirect-ertraege/wertpapierkauf` | Vorschau; einziger derzeit freigegebener Übernahmetyp | Zuordnungen/fehlende Fakten bleiben offen; Kosten- und Steuerdetails zählen nicht zusätzlich | `test_real_pinned_comdirect_handler_upload_preview_and_reopen` |
| comdirect Wertpapierverkauf | `user.comdirect-ertraege/wertpapierverkauf` | Faktenvorschau, Prüfung nötig | Commit unterstützt Verkauf/Lot-Abgang noch nicht | `test_real_pinned_comdirect_sale_and_income_handlers_are_preview_only` |
| comdirect Dividendengutschrift | `user.comdirect-ertraege/dividendengutschrift` | Geldbewegungsvorschau, Prüfung nötig | Keine Bestandsbewegung aus Ausschüttungsstückzahl; Committyp nicht freigegeben | gleicher Test; synthetische PDF |
| comdirect Ertragsgutschrift/Zinsgutschrift | `user.comdirect-ertraege/ertragsgutschrift` | Faktenvorschau, Prüfung nötig | Parserfakten/Bewegung können layoutabhängig fehlen; Committyp nicht freigegeben | gleicher Test, Ertragsgutschrift-Teilmuster |
| comdirect Einlösung | `user.comdirect-ertraege/einloesung` | Geld-/Mengenfakten, Prüfung nötig | Rückzahlung/Kapitalmaßnahme nicht als normaler Kauf behandeln | gleicher Test |
| MiFID-Kosteninformation | `user.comdirect-ertraege/kosteninformation_mifid_ii` | Information – keine Buchung | Kosten sind informativ, keine Zahlung | `test_real_pinned_comdirect_mifid_information_is_non_bookable` |
| Investment-Ausschüttung | `user.comdirect-ertraege/investment_ausschuettung` | Steuerinformation – keine Buchung | Ausschüttungs-/Steuerbasis ist keine Cashbewegung | `test_real_pinned_comdirect_tax_notice_handlers_keep_bases_out_of_cash_movements` |
| Inländische Dividendensteuer | `user.comdirect-ertraege/dividende_steuer_inland` | Steuerinformation – keine Buchung | Nur tatsächliche Steuer-Cashbewegung aus Abrechnung wäre buchungswirksam | gleicher Test prüft Steuerkomponenten und Quellen |
| Vorabpauschale | `user.comdirect-ertraege/vorabpauschale` | Steuerinformation – keine Buchung | Steuerbasis/Freistellungsverbrauch/Jahreswerte nicht als Geldbewegung addieren | `test_real_pinned_comdirect_tax_information_has_no_booking_candidate` |
| comdirect Finanzreport | `comdirect.finanzreport/finanzreport` | Einzelne Parserbewegungen als Prüfung nötig; Saldo-/Bestandsnachweis als Information | Report-Dubletten/Ergänzungen nicht produktiv verdrahtet; Snapshots erzeugen keine Käufe | `test_real_pinned_comdirect_finanzreport_snapshot_stays_information`; `test_real_pinned_comdirect_finanzreport_keeps_each_booking_row_separate` |
| PP-abgeleitete Käufe, Verkäufe, Einlösungen, Ertragsarten und Steuerhinweise (9 Handler) | `portfolio-performance.comdirect/*` | Alle neun Handler einzeln über Plugin-Erkennung, `registry.parse` und DTO-Validierung mit synthetischer PDF geprüft; im Default-V10-Routing nicht erreichbar, wenn ein spezifischer comdirect-Handler denselben Beleg übernimmt | Bei acht überlappenden Titeln wählt die Default-Registry `user.comdirect-ertraege` (Konfidenz 0,98 statt 0,90); beim Finanzreport gewinnt `comdirect.finanzreport` (0,99). MiFID hat keinen PP-Gegenpart. PP-Finanzreport hat heuristische Vorzeichen und bleibt zurückgehalten | `test_all_pp_comdirect_handlers_parse_synthetic_pdf_through_registered_plugin`; `test_default_registry_prefers_comdirect_specific_plugins_over_pp_aliases` |

Damit sind alle 19 ausführbaren Registry-Einträge erfasst. Die neun PP-Handler haben je einen synthetischen Parser-/DTO-Test; für die acht Titelüberschneidungen und den Finanzreport belegt ein zusätzlicher Regressionstest die Auswahl des spezifischen comdirect-Plugins durch die globale Default-Registry. Vollständige Layoutvarianten sind nicht abgedeckt. Der SQLite-Importcommit prüft zusätzlich die Handler-Allowlist und lässt derzeit nur `user.comdirect-ertraege/wertpapierkauf` mit `BUY` zu. Eine manipulierte Vorschau kann diese Grenze nicht umgehen. pbb direkt, Baader-Kryptowährungen und andere Banken sind nicht Teil dieser comdirect-Adapteränderung. Der generische Fallback erzeugt ohne ausreichende Fakten keine Buchung.

V10-12/13 legen PDF-Bytes intern unter Hashnamen ab, lassen echte Parser-Extraktion/Registry/Validierung laufen und persistieren normalisierte Vorschauen. Die oben dokumentierten comdirect Handler werden ausgeführt; nur `user.comdirect-ertraege/wertpapierkauf` darf derzeit als Übernahmevorgang weiterlaufen. Weitere Bewegungsfakten bleiben „Prüfung nötig“, Informationshandler sind nicht buchbar. Instrumente werden anhand der Parser-Event-ISIN gesucht, ersatzweise anhand der WKN nur wenn keine ISIN vorliegt; widersprüchliche oder mehrdeutige Kennungen bleiben sichtbar ungeklärt. Unbekannte Konten/Instrumente bleiben offen; Gebühren-/Steuer-/Handelsdetails zählen nicht zusätzlich zu Parser-Geldbewegungen. Fehlende Angaben, Zuordnungen, Dubletten, Konflikte und handlungsrelevante Parserwarnungen erscheinen als rote, fette Prüfpunkte direkt in der Vorschau. Abbruch während eines Parseraufrufs wird erst nach dessen Rückkehr umgesetzt; wartende/laufende Jobs werden nach Neustart als unterbrochen fehlgeschlagen markiert und nicht automatisch wiederholt.

Fertig, wenn Vorschauwerte unmittelbar mit dem Original vergleichbar sind und noch keine produktiven Buchungen entstanden sind.

## Schritt 5 – Übernahme und Dublettenabgleich

Drei Ebenen: identische Datei per SHA-256; sichere Bankreferenzen im richtigen Kontext; fachliche Vergleichskandidaten aus Konto, Art, Datum, Betrag/Währung, Instrument und Menge. Datum und Betrag allein genügen nie zum automatischen Zusammenführen.

Finanzreports zeilenweise behandeln: bekannte Vorgänge belegen, fehlende Angaben ergänzen, neue Bewegungen übernehmen. Steuerbemessungsgrundlage, Freistellungsverbrauch und Jahreskontrollsumme sind keine zusätzlichen Geldabgänge. MiFID-Kosteninformationen erzeugen keine Kostenbuchung.

Ergebnisse: neu, bereits vorhanden, Ergänzung, Prüfung nötig oder Fehler. Bestätigte Werte bei Konflikten nicht still überschreiben. Dateiablagе, Herkunft, Buchungen und Bestandsindex konsistent übernehmen. Dokumentdatei vor Commit sicher bereitstellen; verwaiste Dateien ausfallsicher bereinigen. Dubletten unmittelbar vor Commit nochmals prüfen.

Fertig, wenn erneuter Import keine zusätzliche Bewegung erzeugt, zwei echte gleichartige Käufe getrennt bleiben und ein zweiter Beleg denselben Vorgang ergänzen kann. Umgekehrte Importreihenfolge muss fachlich dasselbe Ergebnis liefern.

## Schritt 6 – Vollständige Import-Rücknahme

Einzeln, als Auswahl oder alle Importe. Vorschau zeigt Auswirkungen und notwendige Entscheidungen; danach eine klare Bestätigung. Rücknahme entfernt aktive Importwirkungen und ist kein Bankstorno mit künstlichen Gegenbuchungen.

- Beiträge des gewählten Imports entfernen; weiterhin anderweitig belegte Vorgänge erhalten.
- Ergänzungen mit Herkunft zurücknehmen, ohne spätere manuelle Werte zu überschreiben.
- Abhängige Transfers und Anschaffungsbezüge auflösen oder explizit als unvollständig kennzeichnen; Konflikte vor Commit lösbar machen.
- Nur ungenutzte, ausschließlich importierte Stammdaten entfernen. Manuelle und anderweitig verwendete Daten erhalten.
- Externe Originaldateien unverändert lassen. Unreferenzierte eigene Dokumentkopien nach Commit wiederanlaufbar bereinigen.
- „Alle Importe“ lässt manuelle Daten bestehen und ist kein Datenbank-Reset.
- Buchungen, Herkunft und persistenter Bestandsindex in einer Transaktion ändern; Such-/Speichercaches danach auf die neue Revision bringen.
- Erneuter Import zurückgenommener Dokumente ist möglich. Kleines Rücknahmeprotokoll darf erhalten bleiben.

Fertig, wenn auch Ergänzungsbelege, spätere manuelle Änderungen, gemeinsame Quellen und Abbrüche geprüft sind. Im isolierten Fall stellt Rücknahme exakt die ursprünglichen Geld- und Mengenbestände wieder her.

## Schritt 7 – Bestandsindex für sofortiges Blättern

Der Index wird von Anfang an als gezielte Beschleunigung eingeplant. Er enthält kumulierte Salden nur an Änderungstagen je Konto/Währung bzw. Konto/Instrument. Stichtagsabfrage sucht den letzten Punkt kleiner/gleich Datum. Tage ohne Bewegung erzeugen keinen eigenen Datensatz. Keine Tageskopien der vollständigen Datenbank.

Persistenter Index und Buchungen teilen eine Datenrevision und werden atomar aktualisiert. Rückdatierter Import, Korrektur oder Rücknahme berechnet pro betroffener Reihe nur den Abschnitt ab dem frühesten geänderten Wirksamkeitsdatum neu. Lang laufende Aufbereitung findet vor dem kurzen Commit statt; Revision beim Commit erneut prüfen.

Im laufenden Anwendungskern liegen kompakte sortierte Indexreihen im Speicher. Nach Commit wird ein konsistenter neuer Speicherstand veröffentlicht. Leseantworten enthalten eine Revision; keine Mischung alter Geldsalden mit neuen Mengen. Ein alter Oberflächen-Cache wird bei Revisionswechsel verworfen. Nach Neustart wird der persistente Index geladen; keine vollständige Neuberechnung aller Buchungen erforderlich.

Der Index lässt sich vollständig aus Buchungen rekonstruieren. Ein Reparatur-/Prüflauf vergleicht Summen und Revision; unvollständigen Index niemals als aktuellen Bestand ausgeben. Die Speichergröße wächst mit Änderungstagen, nicht mit jeder Kalendersekunde.

Fernzugriff verwendet eine gebündelte Stichtagsabfrage und kleinen Cache für benachbarte Stände. Ein ungesehener Stichtag kann Netzwerklatenz benötigen; „keine Wartezeit“ wird nicht als physikalische Garantie versprochen. Keine unbeschränkte Vorabübertragung aller Stände.

Fertig, wenn lokal bei geladener Übersicht Datumsklick bis konsistenter Anzeige im 95. Perzentil unter 50 ms liegt. Referenzlauf mindestens 100.000 Positionen, dokumentierte Hardware/Kontenzahl, Monats-/Jahressprünge und weit zurückdatierte Änderung prüfen. Kaltstart und Indexpflege separat messen. Keine blockierende GUI während der Aufbereitung. Weitere Optimierung nur nach Messung.

## Schritt 8 – Kleine Web-Testoberfläche

Zunächst serverseitig erzeugte Seiten, Standardkomponenten und dünner HTTP-Adapter. Kein großes Frontend-Framework, keine Chartbibliothek. Lokal betreiben; Fernzugriff erst mit Anmeldung und geeigneter Absicherung. Automatische Tests bleiben erforderlich.

Vier Bereiche: Kontenübersicht, Alle Buchungen, Import und Stammdaten. Import in drei Schritten: Dateien wählen → Ergebnis prüfen → Übernehmen. Eine primäre Aktion je Schritt, sichere Ergebnisse zusammenfassen, nur Probleme einzeln entscheiden. Details, Steuerbestandteile und technische Diagnose auf Anforderung. Tabellen und Texte kopierbar; klare Tastaturbedienung und Statusmeldungen.

Anzeigen: Datum, Konto/Depot, Art, Betrag/Währung, gegebenenfalls Instrument und Menge; Brutto/Netto/Gebühren/Steuern in Details; Originaltext und Dokumentzugriff; Importverlauf und Rücknahme. Währungen nie zusammenzählen. Fehlende Daten als unbekannt kennzeichnen.

Fertig, wenn ein Nutzer ohne technische Parserkenntnisse importieren, Beträge vergleichen, suchen und zurücknehmen kann. Gleiche Aufrufe laufen mit FakeService und echtem Service.

### Online-Stammdatenvorschläge (OpenFIGI)

Entscheidung 8. November 2026: Die Weboberfläche darf Stammdaten für Instrumente bei OpenFIGI (`api.openfigi.com/v3/mapping`) nachschlagen. Zweck ist nur das Vorausfüllen und Ergänzen; der Beleg bleibt die Quelle.

- Ort: Adapter `web/openfigi.py`, nicht `infrastructure`. Er liefert ausschließlich Vorschläge für Formulare; gespeichert wird allein über `save_instrument` mit erwarteter Revision. Domäne, Import, Commit und Zuordnung verwenden OpenFIGI nicht. Wird der Abruf später fachlich genutzt (etwa im Import), wandert er als Vertrag nach `application` und Adapter nach `infrastructure`.
- Nach außen geht nur ISIN bzw. WKN (`ID_ISIN`, `ID_WERTPAPIER`), nie Bestände, Beträge oder Kontodaten. Der Browser spricht OpenFIGI nie direkt an.
- Vorrang: Nur leere Felder werden vorausgefüllt. Im Sammelabruf ist der Name nie vorausgewählt; die Art nur, wenn bisher keine Art aus der Auswahlliste festgelegt ist. Unklare Wertpapiertypen bleiben offen statt geraten.
- Hinterlegen: FIGI und Ticker als Kennungen `openfigi/FIGI` bzw. `openfigi/ticker` mit dem Börsenplatz (`exchCode`) als Kontext; frühere OpenFIGI-Kennungen werden ersetzt, andere Kennungen bleiben. Die Importzuordnung bleibt bei ISIN/WKN.
- Zwischenspeicher im Profilverzeichnis unter `openfigi/`: Treffer 30 Tage, unbekannte Kennung 7 Tage, Netzfehler und Abrufgrenze werden nicht gespeichert. Bündel zu 10 Kennungen (mit Schlüssel 100); bei HTTP 429 stoppt der Abruf, bereits erhaltene Antworten bleiben gespeichert.
- Schalter: `PORTMAN_V10_ONLINE_LOOKUP=0` schaltet den Abruf ab; optionaler Schlüssel in `PORTMAN_V10_OPENFIGI_KEY`. `create_app` ruft ohne ausdrückliche Übergabe nie online ab; erst der lokale Serverstart schaltet ihn nach Umgebung ein. Automatische Tests verwenden einen Ersatzabruf.

Die Instrumentlogos (Elbstream, `web/logos.py`) folgen denselben Regeln zu Ort, Datensparsamkeit (nur ISIN) und Zwischenspeicher (`logos/`, Logo 30 Tage, unbekannte ISIN 7 Tage) mit sichtbarem Quellenhinweis. Schalter: `PORTMAN_V10_LOGOS=0` (auch `false`/`nein`/`aus`/`off`) schaltet den Abruf ab; die Seiten zeigen dann nur Initialen, der Logo-Endpunkt antwortet 404 ohne Netzverkehr (V10-39).

EZB-Referenzkurse (`infrastructure/ecb_rates.py`; Abgleich belegter Devisenkurse, EUR-Umrechnung von Fremdwährungs-Wiederanlagen): V10 fragt zuerst Endpunkt `fx` (nur Währungscode und Zeitraum, Quelle muss `ecb`, Basis `EUR` sein; Werte exakt aus dem JSON-Text). Beim lokalen Start über `start_v10_web.ps1` oder `start_v10_tray.ps1` zeigt `PORTMAN_V10_FX_API_URL` standardmäßig auf `http://192.168.22.81:8765/api/v1`; eine ausdrücklich gesetzte eigene URL bleibt erhalten. Fällt die lokale API aus, meldet eine andere Quelle oder hat im Zeitraum keinen Kurs, gilt weiter der EZB-Datendienst. Automatische Tests verwenden Ersatzabrufe.

Wertpapierkurse aus der Kurs-API (`infrastructure/price_api.py`, Nutzerentscheidung 8. Dezember 2026): nur auf Klick „Kurse abrufen“ (`/neu/bestand`, POST mit Formularschutz) holt `ImportWorkflow.fetch_api_prices` je gehaltenem Wertpapier den letzten Schlusskurs vor dem laufenden Tag bis zum Stichtag (Endpunkt `prices`, ISIN; Krypto ohne Börsen-ISIN über eindeutigen Namenstreffer in `securities`). Werte exakt aus dem JSON-Text, auf 4 Nachkommastellen gerundet (Gleitkomma-Rauschen der Quelle), `GBp` ÷ 100 in GBP. Speicherung in `market_prices` (Quelle `kurs-api:<Anbieter>`), bei Fremdwährung EZB-Kurs des Kurstags in `exchange_rates` (Quelle `ezb`). Bewertung im Kern (`DepotHolding.api_*`): nur wenn der Kurs neuer ist als Report-Kursdatum, Reportstichtag und letzte Abrechnung; Kurswert = Bestand × Kurs ÷ EZB-Kurs in EUR; Kaufwert laut Report bei unveränderter Stückzahl, sonst aus Buchungen (FIFO-Einstand ohne Gebühren); G/V = Differenz. Berechnet, kein Bankwert; in den Summen mit „davon N berechnet“ gezählt, Reportwert im Detailbereich.

Bank und BIC aus der IBAN (V10-41) ohne Onlinedienst: Prüfziffer nach ISO 13616 lokal; Bank und BIC aus der Bankleitzahlendatei der Deutschen Bundesbank (Format „ungepackt“, feste Satzlänge, ISO-8859-1), die als `bankleitzahlen.txt` ins Profilverzeichnis gelegt wird. Aktualisierung: vierteljährlich die aktuelle Datei bei der Bundesbank herunterladen und die alte Datei ersetzen; V10 liest sie bei geänderter Dateizeit neu, ohne Neustart. Die Kontenmaske füllt nur eine leere Bank vor; Vorrang hat der Bankname eines vorhandenen Kontos derselben BLZ, sonst der Name aus der Datei, auf den Importkontext gebracht (z. B. „comdirect“), damit der Import die Kennung findet. Die Abfrage läuft als POST mit Formularschutz, damit die IBAN nicht in URL oder Zugriffsprotokoll erscheint.

## Schritt 9 – Einfache Zeitnavigation in der Kontenübersicht

Eine Leiste: Zurück · Datum mit Kalender · Vor · Schrittweite · Heute. Schrittweiten Tag, Woche, Monat, Jahr und benutzerdefiniert, beispielsweise 10 Tage oder 3 Monate. Alle Konten verwenden denselben Stichtag; keine Dialoge beim Blättern.

Woche = sieben Kalendertage. Monat/Jahr = Kalenderschritt mit erhaltenem Tagesanker: 31. Januar → letzter Februartag → 31. März. Manuelle Datumswahl setzt den Anker neu. Entsprechend Schaltjahre behandeln.

Anzeige zum Tagesende. Geld verwendet Buchungsdatum; Mengen verwenden ausdrücklich festgelegtes Wirksamkeitsdatum, bei Handel grundsätzlich Handelsdatum soweit bekannt. Valuta wird nicht stillschweigend eingesetzt. Bei fehlender Anfangshistorie: „Bestand aus erfassten Buchungen“. Zukünftiges Datum ist keine Prognose und wird gekennzeichnet.

Schnelle Klicks zusammenfassen; letzte Auswahl zählt. Verspätete Antwort darf kein neueres Ergebnis überschreiben. Datum und Daten stets gemeinsam aktualisieren. Nachbarstände bei Fernzugriff vorladen; keine Finanzberechnungen in der View.

Fertig, wenn Monatsenden, Schaltjahre, bewegungslose Tage, Rücknahme alter Importe und schnelle Navigation korrekt und flüssig funktionieren.

## Schritt 10 – Suche, Betrieb und gemeinsame Abnahme

Suche über Originaltext, Verwendungszweck, Referenz, Dokumentname, Instrument, ISIN/WKN und Kontoname. Filter nach Konto, Zeitraum, Betrag/Bereich, Währung, Art und Status. Indexierte SQL-Abfragen und seitenweises Laden; FTS5 erst bei tatsächlichem Bedarf. Keine PDF-Volltextsuche im ersten Umfang. Ziel für erste Suchseite bei 100.000 Positionen: 95. Perzentil unter 300 ms auf dokumentierter Referenzhardware.

Migrationen versionieren, Fremdschlüssel aktivieren, einen koordinierten Schreibpfad verwenden. Konsistente Sicherung von SQLite und Dokumenten; bei offener Datenbank SQLite-Backupverfahren verwenden. Wiederherstellung tatsächlich testen. Jobs abbrechbar, Commit atomar; Netzwerkabbruch bedeutet nicht automatisch fehlgeschlagenen Commit.

| Prüffall | Erwartung |
|---|---|
| Kauf mit Gebühr | Geld und Menge korrekt, Gebühr einmal |
| Ausschüttung mit Steuer | Netto korrekt, Steuer einmal |
| Kaufabrechnung plus Finanzreport | Ein Vorgang, mehrere Belege |
| Steuerinformation ohne Geldbewegung | Kein zusätzlicher Geldabgang |
| Zwei echte identische Käufe | Zwei Vorgänge |
| Eigener Geld-/Depot-/Kryptotransfer | Interne Bewegung, Gebühren gesondert |
| Kleine Kryptomenge, Fremdwährung | Exakt und getrennt |
| Rücknahme einzeln/gesamt | Importwirkungen vollständig entfernt; unabhängige Daten erhalten |
| Timeout und wiederholte Anfrage | Genau eine Übernahme/Rücknahme |
| Alte Änderung und neuer Stichtag | Persistenter und Speicherindex korrekt und revisionsgleich |
| Deaktiviertes Konto | Historie bleibt suchbar |
| Backup/Wiederherstellung | Daten und Dokumente zusammen nutzbar |

Grundversion fertig: Referenzdokument → Vorschau → Übernahme → Betrags-/Bestandskontrolle → erneuter Import ohne Doppelzählung → Ergänzungsbeleg → Rücknahme → korrekter Ausgangsstand. Dazu schnelle Stichtagsnavigation, Suche und geprüfte Sicherung. Noch keine Kurse oder Performanceanalyse erforderlich.

## Ergänzung zu Schritten 2–10 – Freistellungsaufträge und Restbetrag

Diese Funktion gehört zur Grundversion, soweit die benötigten Steuerbelege durch portman-parsers unterstützt werden. Fehlen belegte Angaben, bleibt der Restbetrag ausdrücklich unbekannt. Keine eigene steuerliche Schätzlogik und kein V10-Parser.

### Zuordnung und Speicherung

Ein Freistellungsauftrag wird manuell im Bereich Stammdaten → Steuern gepflegt. Er gehört zu einem gemeinsamen steuerlichen Bank-/Inhaberbezug und einem Steuerjahr, nicht zu einem Wertpapier. Konten und Depots werden diesem Bezug zugeordnet. Gleicher Institutsname allein rechtfertigt keine Zusammenfassung; unterschiedliche Inhaber-/Gemeinschaftsbezüge müssen getrennt bleiben. Im ersten Schritt genügt eine einfache Bezeichnung mit Kontenauswahl, kein umfangreiches Personenverwaltungssystem.

Gespeichert werden erteilter Betrag, Steuerjahr und fachliche Gültigkeit. Änderungen innerhalb eines Jahres überschreiben nicht die historische Gültigkeit. Eine dauerhafte Vorgabe kann Folgejahre vorbelegen, wird aber nicht stillschweigend als bestätigter Auftrag übernommen.

Verbrauchsinformationen stammen aus Imports. Dokumentiert werden Betrag, Bedeutung (Verbrauch, Rest oder Auftrag laut Bank), Einzeländerung oder kumulierter Stand, Steuerjahr, fachlicher Stichtag und Quelle. Dokumentdatum und Verbrauchsstichtag sind getrennt. Werte ohne eindeutige Bedeutung bleiben zur Prüfung offen. Geldbeträge verwenden dasselbe exakte Format wie die Buchungen.

### Verbrauch ohne Doppelzählung

- Freistellungsverbrauch ist Steuerinformation und verändert keinen Geldsaldo.
- Ein kumulierter Bankstand ist bereits eine Summe; er wird nicht zu den enthaltenen Einzelwerten addiert.
- Die Übersicht nutzt einen eindeutigen belegten kumulierten Stand als Anker. Spätere Einzeländerungen werden nur ergänzt, wenn deren Abgrenzung und Vollständigkeit sicher sind. Andernfalls bleibt die Anzeige beim belegten Stand mit dessen Datum.
- Mehrere Dokumente über denselben Verbrauch unterstützen denselben Sachverhalt; keine Mehrfachzählung.
- Korrekturen und Verbrauchsminderungen sind möglich. Nicht pauschal das Maximum früherer Verbrauchswerte verwenden.
- Widersprüchliche Bankangaben werden als Konflikt angezeigt. Keine stille Auswahl allein nach Importreihenfolge.
- „Verfügbar“ wird aus dem für den angegebenen Quellenstand gültigen Auftrag minus bestätigtem Verbrauch berechnet oder als expliziter Bank-Restwert mit Quelle angezeigt. Widersprüche zwischen beiden Darstellungen bleiben sichtbar; keine doppelte Berechnung aus verschiedenen Grundlagen.
- Negative Differenzen werden als Inkonsistenz angezeigt, nicht still auf null begrenzt.

### Anzeige und Stichtag

In der Kontenübersicht erscheint auf Anforderung eine kompakte Steuerzeile: „Freistellungsauftrag [Jahr]: erteilt … · genutzt … · verfügbar … · Bankstand vom …“. Beispielwerte sind keine persönlichen Ist-Daten. Gemeinsam genutzte Aufträge heißen „gemeinsam für diese Konten/Depots“ und werden in Summen genau einmal pro Steuerbezug gezählt.

Die Zeitnavigation wählt das passende Steuerjahr und den zum Stichtag gültigen Auftrag. Es werden nur Verbrauchsbelege mit fachlichem Stichtag bis zum gewählten Datum verwendet. Ein später importierter Beleg für einen früheren fachlichen Stichtag darf die historische Sicht verbessern; dies ist keine Rekonstruktion dessen, was dem Programm damals bereits bekannt war. Falls kein exakter Tagesstand belegt ist, zeigt die Oberfläche den letzten belegten Stand und dessen Datum, nicht einen vermeintlich aktuellen Tageswert.

Ein historischer Vorjahresrest wird nicht ins neue Jahr addiert. Fehlt ein bestätigter Anfangs-/Verbrauchsstand, bedeutet das „Verbrauch/Rest unbekannt“ und nicht „alles frei“. Keine automatische Gleichsetzung von Ausschüttungsbrutto, steuerpflichtiger Bemessungsgrundlage und tatsächlichem Verbrauch. Eine Vorabpauschaleninformation kann Verbrauch belegen, ohne eine zusätzliche Geldbuchung auszulösen.

### Schnittstelle, Rücknahme und Geschwindigkeit

Die Anwendungsfälle save_exemption_order und get_tax_summary liefern Steuerbezug, Jahr, Auftrag, Verbrauch, Rest, fachlichen Quellenstand, Herkunft, Vollständigkeit und Konfliktstatus. Die Oberfläche berechnet den Rest nicht eigenständig. Kontenübersicht und Steuerdaten verwenden eine konsistente Datenrevision.

Importierte Steuerangaben erhalten dieselbe Herkunftsverwaltung wie andere Ergänzungen. Rücknahme entfernt nur die entsprechenden Beiträge und ermittelt den verbleibenden belegten Stand neu. Ein manuell gepflegter Auftrag bleibt bestehen. Gemeinsam belegte Informationen bleiben erhalten. Ein bankseitig gemeldeter Auftragsbetrag überschreibt die manuelle Vorgabe nicht ungeprüft.

Für schnelles Blättern reicht eine kompakte sortierte Reihe steuerlicher Änderungspunkte pro Bezug/Jahr im Anwendungskern. Sie wird bei relevanten Änderungen aktualisiert, bei Bedarf rekonstruiert und gemeinsam mit der Kontenübersicht abgefragt. Kein separates Steuerberechnungssystem und keine täglichen Steuerkopien.

### Abnahme

Gemeinsamer Auftrag für Giro und Depot; getrennte Inhaberbezüge derselben Bank; Auftragsänderung innerhalb des Jahres; Einzelverbrauch plus überlappender kumulierter Report; Korrektur mit sinkendem Verbrauch; fehlender Bankstand; widersprüchliche Angaben; Jahreswechsel; historisches Datum; Vorabpauschale ohne Geldbewegung; Rücknahme bei verbleibenden Quellen. Jede Änderung muss in Übersicht und Historie ohne Doppelzählung erscheinen.

## Späterer Ausbau – ausdrücklich nicht im ersten Lieferumfang

Weitere freigegebene Dokumenttypen/Parser nach Bedarf; endgültige Desktopoberfläche mit demselben Vertrag; zentrale Instanz auf PC/Heimserver; responsive Handyansicht. Die zentrale Instanz besitzt SQLite, Geräte greifen per API zu. Keine gemeinsam geöffnete SQLite-Datei im Netzwerkordner und keine Mehrgeräte-Offline-Synchronisation zum Start.

Danach Kurse, Wechselkurse, Marktwerte und erst nach geprüften Geldflüssen TWR/IRR. Chartbibliotheken erhalten Anzeigezeitreihen aus der Schnittstelle; Analysebibliotheken werden über kleine Adapter angebunden. Instrumentstammdaten und kontextbezogene Symbole bleiben getrennt von zeitabhängigem KGV mit Quelle und Berechnungsbasis. Kryptospezialvorgänge und Fundamentaldaten sind optionale Erweiterungen.

Frühere 206 unsichere Buchungskandidaten bleiben zurückgehaltener Prüfbestand; die zurückgestellten 10/33 Altfälle blockieren V10 nicht. Zahlen sind historische Hinweise und wurden für diesen Entwurf nicht erneut auditiert.

## Nächster konkreter Arbeitsschritt

Schritt 1–3 vorbereiten: tatsächliche Parser-API prüfen, DTOs/ApplicationService festlegen, vier Referenzvorgänge durchmodellieren und Zahlenformat einschließlich indexierter Bestandsrechnung messen. Erst dann die erste Migration und den ersten vollständigen Importweg implementieren. Oberfläche kann nach Freigabe des Vertrags mit Testdaten unabhängig entstehen.


## Ergänzung 6. November 2026 – jederzeit prüfbare Änderungen

Alle Kontobuchungen, insbesondere Girohistorien, erhalten kontinuierliches Scrollen mit automatischem Nachladen, Suche und kombinierbare Filter. Sortierung und Filter liegen im Datenzugriff, nicht im View. Gegenparteien sind nur bei erfassten Angaben durchsuchbar. Einzelzellen, Zeilen und alle gefilterten Treffer sind kopierbar, bei großen Treffermengen über eine eigene seitenübergreifende Kopieraktion statt nur der geladenen Zeilen.

Jeder abgeschlossene Arbeitsschritt bekommt einen reproduzierbaren Testweg: zunächst ein ausführbares Kernbeispiel, später einen einzigen lokalen Startbefehl für die Web-Testoberfläche mit Browseröffnung. Branch, Commit und Testdatenprofil sind sichtbar. Ein separater Testbestand schützt echte Daten. Pro Übergabe: neue Funktion, Ort, Schritte, Soll-Ergebnis, Stand und Einschränkungen.

Implementiert, automatisch geprüft und durch den Nutzer geprüft sind getrennte Zustände. Keine Nutzerfreigabe erfinden. Zwischenstände während der Entwicklung müssen nicht fertig sein; übergebene Prüfstände müssen startbar sein. Die Launcher für eine echte Webanwendung werden erst mit dieser Anwendung geliefert. Das beigefügte Vorbereitungspaket besitzt noch keinen Webserver und keine Importoberfläche.


## Lokaler Analysecache für Kursreihen (11.12.2026)

`infrastructure.market_cache.MarketDataCache` speichert tägliche Schlusskurse, bereinigte Schlusskurse und EZB-Referenzkurse als Dezimaltext in einer separaten SQLite-Datei. Der Workflow stellt sie durch `market_data_cache()` neben der V10-Datenbank bereit. Keine Buchungswirkung, keine automatische Änderung der bestehenden Bewertungs-/Renditelogik und keine PyPortfolioOpt-Abhängigkeit. Der Cache ist als Python-Schnittstelle, CLI und neue Webansicht unter `/neu/kurscache` verfügbar.

`refresh(instrument, start, end, provider="yahoo", kind="price")` lädt ausschließlich auf ausdrücklichen Aufruf vom Dataserver. Für Wechselkurse gilt `kind="fx"` und z. B. `instrument="USD"`; die Basis ist EUR. CLI-Aktualisierung lädt die benötigten Fremdwährungen mit. `PORTMAN_V10_DATASERVER_URL` setzt den Server (lokaler Tray-/Web-Start: `http://192.168.22.81:8765`); alternativ `--api-url`. Sowohl Basis-URL als auch `/api/v1`-URL werden akzeptiert. Quellenwahl ist explizit, ohne stillen Fallback.

Die Aktualisierung verwendet Seitennavigation und lädt nach dem ersten Abruf fehlende Zeiträume plus sieben Tage Überlappung. Erfolgreich abgefragte Zeiträume werden gesondert erfasst, damit Wochenenden am Anfang nicht jedes Mal einen Vollabruf auslösen. `full=True` bzw. `--full` lädt den gesamten Zeitraum erneut, etwa nach älteren Split-/Dividendenkorrekturen. Nur im Überlappungsbereich entdeckte Korrekturen werden beim normalen Update übernommen. Fehler einer Seite oder ungültige/widersprüchliche Werte erhalten den bisherigen Beobachtungsbestand; die letzte Fehlermeldung bleibt separat sichtbar. Gleichzeitige Aktualisierer werden durch die SQLite-Schreibtransaktion serialisiert (30 Sekunden Wartezeit); längere Konkurrenz kann einen SQLite-Timeout liefern.

`read()` und `quality()` greifen ausschließlich lokal zu. `eur_series()` liest Preis- und FX-Daten innerhalb einer SQLite-Lesesnapshot-Transaktion. GBp/GBX werden durch 100 geteilt, Fremdwährungswerte durch den belegten EZB-Wert (Fremdwährung je EUR). Nur Referenzkurse am Kurstag oder bis zu sieben Kalendertage davor sind zulässig; fehlende Werte bleiben `None`. Originalwährung und Rohwerte bleiben im Cache unverändert. Bereinigte Kurse werden niemals durch unbereinigte ersetzt.

`quality()` zeigt Zeitraum, Zeilenanzahl, letzten Kurs, mögliche Veraltung, fehlende bereinigte Werte, fehlende Wechselkurse und den letzten Abrufstatus. Werktage ohne Kurs sind Prüfhinweise, da kein vollständiger Börsenkalender vorliegt. Es gibt keine automatische Auffüllung fehlender Wertpapierkurse. Angefangene Tageskerzen werden nicht geladen.

Reproduzierbare Verwendung aus `portman-v10/` in PowerShell (Datenbankpfad an das gewünschte Profil anpassen):

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -m portman_v10.infrastructure.market_cache refresh --database data/analysis/market_cache.sqlite --isin US0378331005 --from 2026-12-01 --to 2026-12-10 --api-url http://gotify:8765
.\.venv\Scripts\python.exe -m portman_v10.infrastructure.market_cache check --database data/analysis/market_cache.sqlite --isin US0378331005 --from 2026-12-01 --to 2026-12-10
.\.venv\Scripts\python.exe -m portman_v10.infrastructure.market_cache export --database data/analysis/market_cache.sqlite --isin US0378331005 --from 2026-12-01 --to 2026-12-10
```

`check` und `export` funktionieren offline. `export` liefert bereinigte Tageswerte in EUR als JSON, mit Kursdatum, Abrufzeit und verwendetem FX-Datum. Ein fehlgeschlagenes `refresh` liefert einen Fehlerbericht; anschließend lassen sich bestehende Daten weiterhin lokal verwenden.


### Kurscache in der neuen Weboberfläche

Navigation „Kurscache“ → ISIN/Symbol, Quelle und Zeitraum bis spätestens gestern wählen. „Datenqualität prüfen“ fragt ausschließlich den lokalen Cache ab. „Aktualisieren“ startet einen Hintergrundlauf für Kurse und benötigte Wechselkurse. Fortschritt und Einzelmeldungen werden angezeigt; htmx prüft den Status alle zwei Sekunden und lädt die Qualitätsansicht nach Abschluss neu. Ohne JavaScript funktioniert der Link „Status erneut laden“. Eine laufende Webaktualisierung blockiert weitere Starts mit HTTP 409. Der Formularschutz der übrigen Schreibaktionen gilt auch hier. „Gesamten Zeitraum auf Korrekturen prüfen“ startet einen Vollabgleich. Ein GET startet niemals einen Datenabruf.

Qualitätsansicht: Anzahl der Kurstage, erster/letzter Kurs, Abstand zum gewünschten Enddatum, letzte Abrufzeit und Fehler, fehlende bereinigte Kurse, fehlende FX-Werte sowie Werktage ohne Beobachtung. Die betroffenen Daten sind aufklappbar. Feiertage/Handelspausen werden nicht ohne Börsenkalender als bestätigte Fehler bezeichnet. Die Webansicht nutzt die Anwendungsmethoden `market_cache_quality()` und `refresh_market_cache()`; keine SQL-/Finanzlogik in den Vorlagen.

„Alle Wertpapiere aktualisieren“ startet denselben Hintergrundmechanismus für alle in V10 erfassten ISINs. Das ISIN-Feld darf dabei leer bleiben. Die Quelle und der Zeitraum gelten für den gesamten Lauf; Fremdwährungen werden je Lauf nur einmal geladen. Einzelprobleme und übersprungene Einträge ohne ISIN erscheinen im Abschlussbericht.


### Erste Portfoliooptimierung aus dem lokalen Cache (11.12.2026)

Unter `/neu/optimierung` werden ausgewählte ISINs ausschließlich offline ausgewertet. `MarketDataCache.price_matrix()` bildet gemeinsame bereinigte EUR-Kurstage aus einer einzigen SQLite-Lesesnapshot-Transaktion. Fehlende Reihen oder FX-Kurse führen zu weniger gemeinsamen Tagen; sie werden nicht aufgefüllt oder still aus der Auswahl entfernt. Die Datenabdeckung wird im Ergebnis ausgewiesen.

Die optionale Abhängigkeit `analysis = ["PyPortfolioOpt==1.6.0", "scipy>=1.16,<1.18"]` ist mit `pip install -e '.[analysis]'` installierbar. Der Import erfolgt erst bei einer Berechnung. Die Rechenbibliotheken laufen in V10, nicht auf dem 512-MiB-Dataserver. Methoden: Minimum-Volatilität mit nichtnegativen Gewichten und einstellbarer Positionsobergrenze; HRP ohne Positionsobergrenze. Unmögliche Grenzen, weniger als zwei/mehr als 80 Wertpapiere, weniger als 60 gemeinsame Kurstage und konstante Reihen werden zurückgewiesen. Die Mindestdauer ist eine technische Schutzgrenze, keine Zusicherung statistischer Aussagekraft.

Die Anzeige vergleicht geschätzte jährliche Schwankung mit einer gleichgewichteten Auswahl, bewertet anhand derselben Ledoit-Wolf-Kovarianz. Annualisierung: 252 Beobachtungen. Die Rechnung ist keine Renditeprognose. Es werden keine Buchungen oder Handelsaufträge erzeugt. Prozentwerte sind gerundet; eine Datenprüfsumme, der tatsächliche Zeitraum und die PyPortfolioOpt-Version identifizieren die verwendete Rechnung. Dauerhafte Ergebnisablage und Backtests sind weitere, noch nicht umgesetzte Schritte. Der Ist-Depotvergleich ist nachfolgend beschrieben.


### Depotvergleich und Wertpapierauswahl (11.12.2026)

`/neu/optimierung` bietet Depot und Bewertungsstichtag (Standard heute) sowie eine Checkboxliste der erfassten ISINs mit Namen und Istwerten. Gehaltene Wertpapiere sind beim ersten Aufruf gewählt; neue Zielpositionen können hinzugefügt werden. „Auswahl laden“ übernimmt einen geänderten Depotumfang/Stichtag ohne Berechnung. Mit JavaScript stehen „Alle auswählen“, „Nur gehaltene“ und „Auswahl leeren“ bereit; die Checkboxen funktionieren auch ohne JavaScript. Auswahl und Einstellungen bleiben nach einem Berechnungsfehler erhalten.

Der Kern verwendet dieselbe Bewertung wie die Depotansichten (`portfolio_weights`, einschließlich vorhandener berechneter EUR-Werte). Dieselbe ISIN in mehreren Depots wird aggregiert. Der Bewertungsstichtag und die Datenrevision werden im Ergebnis genannt; zugrunde liegende Kurse können älter sein. Die Analysecache-Aktualisierung ändert diese vorhandenen Depotbewertungen nicht automatisch. Bewertungsquelle und Kursalter sollten bei auffälligen Abweichungen in der Depotansicht geprüft werden.

Ist- und Zielgewichte werden innerhalb der ausdrücklich gewählten Wertpapiere verglichen (jeweils 100 %). Zielwerte in EUR verteilen den bewerteten Wert dieser Auswahl; nicht gewählte Wertpapiere und Geldkonten zählen nicht zum Budget. Die Ergebnisansicht zeigt die Anzahl weiterer gehaltener ISINs und nicht auswählbarer Positionen ohne ISIN. Bei fehlender/nicht eindeutiger EUR-Bewertung, unbekannter Menge oder negativen Werten einer gewählten Position wird der Ist-Vergleich samt Risikovergleich als unbekannt behandelt; die reine Modellgewichtung kann weiterhin berechnet werden. Ist die Auswahl nur eine Teilmenge, ist deren Risikokennzahl keine Risikokennzahl des Gesamtdepots.

Ist-/Zielanteile, Differenz in Prozentpunkten, Ist-/Zielwerte in EUR und Differenzbeträge werden im Anwendungskern berechnet. Das Risikomodell bewertet Ist- und Zielgewichte mit derselben Kovarianz und derselben Kursmatrix. Der Vergleich ist eine Vorschau ohne Handelsausführung. Anteile, Centbeträge und Risikowerte sind für die Anzeige gerundet; Summen können dadurch geringfügig abweichen.


### Erweiterte Optimierung und gemeinsame Methodengrafiken (11.12.2026)

Die ersten neun Methoden: Minimum-Volatilität, HRP, maximale Sharpe-Ratio, minimale Schwankung bei Zielrendite, maximale Rendite bei Risikolimit, quadratische Nutzenoptimierung, Gleichgewichtung, inverse Volatilitätsgewichtung und Renditemaximum ohne Risikolimit. Die Positionsgrenze gilt außer bei HRP für alle Methoden; inverse Volatilitätsgewichte werden unter der Grenze proportional auf die verbleibenden Positionen verteilt. Nutzenoptimierung verwendet eine positive Risikoaversion. Risikofreier Zins, Zielrendite und Risikolimit werden im Formular in Jahresprozent eingegeben. Nur die jeweiligen Ziele verwenden diese Parameter; die Sharpe-Kennzahlen aller Vergleiche verwenden denselben risikofreien Zins.

Die Renditeschätzung ist das arithmetische Mittel historischer Tagesrenditen × 252. Schwankung und Sharpe verwenden dieselbe Ledoit-Wolf-Kovarianz. Rendite- und Risikoziele werden nach dem Solveraufruf kontrolliert, Gewichte auf Summe/Endlichkeit/Positionsgrenze geprüft. Der Minimum-Varianz-Solver verwendet CLARABEL mit expliziter Genauigkeit. Es gibt keine Garantie für künftige Renditen.

„Alle Methoden vergleichen“ verwendet einen gemeinsamen lokalen Kurssnapshot. Fehlgeschlagene Einzelmethoden werden mit Gründen aufgeführt. Grafiken: Rendite-Risiko-Effizienzkurve mit nummerierten Methodenpunkten, Vergleich der Rendite-/Risiko-/Sharpe-Kennzahlen, Gewichtungs-Heatmap (Zellen zeigen Prozentwerte), sowie weiterhin Ist-/Zielbalken und Schwankungsbalken. Die Effizienzkurve wird durch bis zu zwölf Zielrenditen unter der geltenden Positionsgrenze angenähert; fehlgeschlagene Kurvenpunkte werden ausgelassen. Die Detailbalken zeigen die erste erfolgreiche Methode (normalerweise Minimum-Volatilität), die ausdrücklich genannt wird. Die Ansicht zeigt die gewählte Methode als Ergebnisüberschrift und behält Scroll-/Rechenstatus bei.

### Verlustoptimierung und Bilderklärungen (11.12.2026)

Sechs weitere Methoden: minimale Semivarianz, minimaler CVaR und minimaler CDaR, jeweils auch mit Zielrendite. PyPortfolioOpt verwendet hierfür die vollständigen gemeinsamen Tagesrenditen und CLARABEL; die Positionsgrenze und das Renditeziel werden nach der Lösung kontrolliert. Für diese sechs rechenintensiveren Varianten gilt eine sichtbare Grenze von 5000 Tagesrenditen; längere Zeiträume werden abgelehnt, nicht still gekürzt. Im Methodenvergleich bleiben erfolgreiche Verfahren verfügbar, gescheiterte werden begründet angezeigt.

Alle Ergebnisportfolios erhalten zusätzlich drei empirische Kennzahlen: Semideviation gegen null Tagesrendite (annualisiert mit 252), CVaR der Tagesverluste und CDaR der additiven Rückgänge. CVaR/CDaR verwenden das einstellbare Konfidenzniveau (Standard 95 %, über 50 und unter 100 %). Der schlechteste Anteil wird mit anteiliger Randbeobachtung gemittelt. Die effektive Beobachtungszahl wird angezeigt. CVaR darf negativ sein; CDaR basiert auf aufsummierten Renditen ohne Zinseszins, nicht auf einem geometrischen maximalen Depotverlust. CVaR und CDaR sind nicht annualisiert.

Drei zusätzliche Balkendiagramme zeigen dieselben Portfolios oder Methoden mit jeweils eigener Skala und Nullachse, einschließlich negativer Werte. Unter jeder Grafik der Optimierungsseite steht eine Bilderklärung zu Inhalt, Lesart und Aussagegrenzen; auch Heatmap und bisherige Effizienz-/Gewichtungs-/Schwankungsgrafiken sind erläutert. Die Minimum-Varianz-Effizienzlinie wird ausdrücklich von den anderen Risikozielen unterschieden.

### Diversifikation, Risikobudgets und depotbezogene Optimierung (11.12.2026)

Fünf weitere Ansätze verwenden CVXPY/CLARABEL aus der bereits vorhandenen Analyseumgebung; keine zusätzliche Installation erforderlich:

- Risikoparität: gleichmäßige logarithmische Risikobudgets, konvexe Zielfunktion 0,5 xᵀΣx − Mittelwert(log(x)). Homogene Nebenbedingung xᵢ ≤ Positionsgrenze × Summe(x), anschließend Normierung auf 100 %. Ohne bindende Grenzen gleiche relative Risikobeiträge; mit Grenzen können die Beiträge abweichen. Die Kovarianz wird für die numerische Skalierung durch ihre mittlere Diagonale geteilt, was die normierte Lösung nicht ändert. Mathematische Grundlage: [CVX Risk budget allocation](https://www.cvxgrp.org/cvx_short_course/docs/exercises/notebooks/13.20.html).
- Maximale Diversifikation: maximiert (wᵀσ)/sqrt(wᵀΣw). Konvexe Transformation mit σᵀx=1, minimaler Varianz und homogenen Positionsgrenzen, danach Normierung.
- Minimum-Korrelation: minimiert wᵀCorr w bei vollständig investierter, nicht negativer Gewichtung und Positionsgrenze. Corr wird aus derselben Ledoit-Wolf-Kovarianz standardisiert.
- Minimale Depotabweichung bei Zielrendite: minimiert (w−w_ist)ᵀΣ(w−w_ist) unter Zielrendite und Positionsgrenze.
- Minimale Umschichtung bei Risikolimit: minimiert 0,5 × Summe(abs(w−w_ist)) unter jährlichem Schwankungslimit und Positionsgrenze.

Die letzten beiden Methoden benötigen eine vollständig bewertete Ist-Auswahl mit positivem Depotwert. Ohne diese Bewertung werden sie mit einer verständlichen Fehlermeldung im Methodenvergleich ausgelassen. Zielrendite, Risikolimit, Gewichtssumme und Positionsgrenze werden nach der Lösung überprüft. Die Modelle enthalten keine Gebühren, Steuern, Geldkonten oder Mindesthandelsgrößen.

Neue Kennzahlen: relative Risikobeiträge wᵢ(Σw)ᵢ/(wᵀΣw), Diversifikationsverhältnis, effektive Positionszahl 1/Summe(w²), einseitiger Umschichtungsanteil und annualisierter Tracking Error zur Ist-Auswahl. Neue Grafiken: Kapitalanteile gegen Risikobeiträge pro Wertpapier (mit negativen Beiträgen), Diversifikationsbalken aller Vergleichsportfolios und Punktdiagramm Umschichtung gegen Tracking Error. Gemeinsame Skalen innerhalb der jeweiligen Grafik, vollständige Zahlen/Legenden und Bilderklärung jeweils darunter; die Detailgrafik nennt ihre konkrete Methode. Ein automatischer HTML-Test prüft die Bilderklärung innerhalb jeder Figure. Diese Grafiken sind historische Modellvergleiche und kein Backtest.

### Weitere Verlustmaße und Gewichtsstreuung (11.12.2026)

Fünf Ergänzungen nutzen die vorhandene CVXPY-/CLARABEL-Umgebung, ohne neue Abhängigkeiten:

- Minimaler maximaler additiver Rückgang: lineares Modell mit u₀=0, uₜ≥0, uₜ≥uₜ₋₁−rₜᵀw und uₜ≤Maximum; minimiert das Maximum. Bewertet Rückgänge der aufsummierten Tagesrenditen vom bisherigen Höchststand, ohne Zinseszins.
- Minimale mittlere absolute Abweichung (MAD): minimiert Mittelwert(abs((rₜ−Mittelwert(r))ᵀw)). Zentrierung an den historischen Renditemittelwerten; beide Abweichungsrichtungen zählen.
- Minimale durchschnittliche Tagesverluste: minimiert Mittelwert(max(−rₜᵀw,0)); Gewinn- und Nulltage bleiben mit null im Nenner enthalten. Kein bedingter Verlustmittelwert nur der Verlusttage.
- Minimum-Volatilität mit L2-Streuung: minimiert wᵀΣw / Mittelwert(diag(Σ)) + λ Summe(w²). λ ist dimensionslos, Standard 1, gültig 0–1000; null entspricht Minimum-Volatilität. Die Skalierung der Kovarianz macht die Stärke im Formular vergleichbarer. Grundlage der zusätzlichen L2-Zielfunktion: [PyPortfolioOpt Mean-Variance](https://pyportfolioopt.readthedocs.io/en/latest/MeanVariance.html).
- Maximale Gewichtsentropie bei Zielrendite: minimiert Summe(w log(w)) unter dem vorhandenen Jahresrenditeziel. Verwendet die stetige Fortsetzung 0 log(0)=0. Grundlage: [CVXPY Entropy maximization](https://www.cvxpy.org/examples/applications/max_entropy.html).

Nicht negative, vollständig investierte Gewichte und Positionsgrenzen gelten für alle fünf Ansätze. Das Renditeziel wird nach der Lösung kontrolliert. Die drei szenariobasierten Verfahren sind auf 5000 gemeinsame Tagesrenditen begrenzt; längere Zeiträume werden begründet abgelehnt. Alle Ergebnisportfolios erhalten zusätzlich MAD, durchschnittlichen Tagesverlust, größten additiven Rückgang und normalisierte Gewichtsentropie. Letztere ist −Summe(w log(w))/log(Anzahl gewählter Wertpapiere), angezeigt als 0–100 %. Sie und die effektive Positionszahl sind Kapitalstreuungsmaße ohne Korrelationen.

Grafiken: drei zusätzliche Vergleichsdiagramme für MAD, Tagesverluste und maximalen additiven Rückgang; Gewichtsentropie mit effektiver Positionszahl; zeitlicher additiver Rückgang für die konkrete Detailmethode, Gleichgewichtung und gegebenenfalls Ist-Auswahl. Die Kurven verwenden konstant gehaltene Gewichte und dieselbe Historie wie die Optimierung, ohne Zinseszins/Handelskosten/Steuern; sie werden ausdrücklich nicht als unabhängiger Backtest oder tatsächliche Depotentwicklung bezeichnet. Die horizontale Achse zählt gemeinsame Kursbeobachtungen, keine gleichmäßig gefüllten Kalendertage. Nur die Anzeige wird auf höchstens 402 Punkte je Kurve verdichtet, mit erhaltenen Endpunkten und Extremwerten pro Abschnitt; Kennzahlen und Solver verwenden weiterhin alle Daten. Jedes Diagramm besitzt eine eigene Bilderklärung zu Lesart, Einheiten und Grenzen.

### Wachstum, Rückgangstiefe und robuste Renditeschätzung (11.12.2026)

Fünf Ergänzungen verwenden dieselben lokalen Kurse und die vorhandene CVXPY-/CLARABEL-Umgebung:

- Kelly-Wachstumsoptimierung ohne Hebel: maximiert Mittelwert(log(1+rₜᵀw)). Gewichte sind vollständig investiert, nicht negativ und durch die Positionsgrenze beschränkt. Keine Kreditaufnahme oder Leerverkäufe. Ein nicht endliches logarithmisches Wachstum wird ausdrücklich zurückgewiesen. Die Szenariorechnung ist auf 5000 gemeinsame Tagesrenditen begrenzt.
- Minimale quadratische additive Rückgangstiefe: minimiert Mittelwert(uₜ²), wobei uₜ den additiven Rückgang vom bisherigen Höchststand darstellt. Berichtete Kennzahl ist sqrt(Mittelwert(uₜ²)); die Minimierung ist äquivalent. Tiefe Rückgänge werden stärker gewichtet, längere Rückgangsphasen über mehr Beobachtungstage erfasst. Kein geometrischer Ulcer-Index. Szenariogrenze 5000 Tagesrenditen.
- Minimaler schlechtester Tagesverlust: minimiert Maximum(−rₜᵀw) über alle gemeinsamen Tagesrenditen. Bei ausschließlich positiven Portfoliotagen darf der Wert negativ sein; er wird nicht auf null gesetzt. Szenariogrenze 5000 Tagesrenditen.
- Robuste Rendite mit ellipsoidaler Schätzunsicherheit: maximiert μᵀw − κ sqrt(wᵀΣw × 252/T), mit annualisierter Renditeschätzung μ, annualisierter Ledoit-Wolf-Kovarianz Σ und T Tagesrenditen. κ ist der dimensionslose Unsicherheitsfaktor (0–10, Standard 1); null entspricht Renditemaximierung. Die Kovarianzwurzel wird über die Eigenzerlegung gebildet und unterstützt auch semidefinite Matrizen. Die Unsicherheitsskala folgt aus der Annahme unabhängiger und gleich verteilter Tagesrenditen. Sie ist kein kalibriertes Konfidenzintervall. Grundlage der ellipsoidalen Zielfunktion: [Portfolio Optimization, Robust Portfolio Optimization](https://portfoliooptimizationbook.com/book/14.2-robust-portfolio-optimization.html).
- Maximale Gewichtsentropie bei Risikolimit: maximiert −Summe(w log(w)) unter jährlichem Schwankungslimit und Positionsgrenze. Das Risikolimit wird nach der Lösung kontrolliert; bei unerreichbarem Limit folgt eine verständliche Fehlermeldung. Verwendet das vorhandene Risikolimit-Feld.

Neue Kennzahlen für alle Vergleichsportfolios: quadratische Rückgangstiefe, schlechtester Tagesverlust, annualisiertes mittleres logarithmisches Wachstum, Modell-Standardfehler der jährlichen Renditeschätzung und Rendite nach Unsicherheitsabschlag. Log-Wachstum wird als Log-% p. a. bezeichnet und nicht mit gewöhnlichen Renditeprozenten gleichgesetzt. Nicht berechenbare Log-Werte bleiben unbekannt und werden in dieser Grafik ausgelassen. Berechnung der Log-Funktion: [CVXPY log1p](https://www.cvxpy.org/functions/index.html).

Vier zusätzliche Grafiken: quadratische Rückgangstiefe und schlechtester Tagesverlust als Vergleichsbalken, logarithmisches Wachstum mit vorzeichenrichtiger Nullachse sowie Renditeschätzung gegen Wert nach Modellabschlag als verbundene gefüllte/offene Punkte. Gemeinsame Skalen innerhalb jeder Grafik und Zahlenwerte machen auch negative Werte nachvollziehbar. Die Bilderklärung steht jeweils darunter. Sie erläutert insbesondere fehlende Prognose-/Konfidenzgarantie und die Annahmen des Standardfehlers. Die schon vorhandene Entropiegrafik dient zugleich dem Verfahren mit Risikolimit. Keine neue Bibliothek, keine Änderung an Buchungen oder tatsächlichen Depotbeständen.

### Sortino, Omega und historischer Renditerückstand (11.12.2026)

Drei Ergänzungen benötigen keine neue Bibliothek:

- Maximale Sortino-Ratio: jährliche arithmetische Überschussrendite über einem frei wählbaren Mindestziel geteilt durch die annualisierte Ziel-Abwärtsschwankung. Der Nenner verwendet alle Tagesbeobachtungen, mit null für Tage oberhalb des Mindestziels. Technische Umsetzung als homogen transformiertes Kegelprogramm, anschließend Normierung auf 100 %. Voraussetzung ist eine erreichbare positive Überschussrendite und ein endliches Verhältnis. Grundlage der Kennzahl: [CME, Sortino: A Sharper Ratio](https://www.cmegroup.com/content/dam/cmegroup/education/files/sortino-a-sharper-ratio.pdf).
- Maximale Omega-Ratio: Summe der täglichen Überschreitungen / Summe der Unterschreitungen desselben Mindestziels. Die implementierte konvexe Optimierung setzt einen erreichbaren positiven erwarteten Überschuss voraus, also Omega > 1. Vergleichskennzahlen anderer Portfolios dürfen kleiner sein. Die homogene lineare Form nutzt Omega = 1 + mittlerer Überschuss / mittlere Unterschreitung, beschränkt das mittlere transformierte Verlustmaß auf 0,01 (reine Skalierungswahl) und normiert danach die Gewichte. Grundlage: [Kapsos et al., Optimizing the Omega Ratio using Linear Programming](https://cs.uwaterloo.ca/~yuying/Courses/CS870_2012/Omega_paper_Short_Cm.pdf).
- Minimaler maximaler historischer Renditerückstand: minimiert maxₜ(maxᵢ(rₜᵢ) − rₜᵀw). Die Referenz ist der im Nachhinein bekannte Gewinner jedes Tages innerhalb der Auswahl. Sie ist keine vorab handelbare Strategie, kein echter Vergleichsindex und kein Depotverlust. Die Kennzahl wird in Prozentpunkten pro Tag angegeben und nicht annualisiert.

Das neue Mindestziel-Feld gilt ausschließlich für Sortino/Omega: −100 bis 100 % p. a., Standard null; arithmetische Umrechnung in ein Tagesziel durch Division durch 252. Die Verhältnisoptimierungen und der Renditerückstand sind auf 5000 gemeinsame Tagesrenditen begrenzt. Positionsgrenzen, nicht negative Gewichte und Vollinvestition bleiben erhalten. Nicht endliche Verhältnisse (keine Zielunterschreitung) werden als unbekannt behandelt; die Solver melden unbeschränkte Fälle verständlich. Bei nicht erreichbarem positivem Überschuss folgt ein Hinweis, das Ziel oder die Auswahl zu ändern. Keine stillen Nullwerte und keine behauptete Lösung für Omega ≤ 1.

Drei zusätzliche Diagramme zeigen Sortino und Omega als Verhältniszahlen sowie den größten Tagesrückstand in Prozentpunkten. Eigene Skalen, Nullachsen, Zahlenwerte und Bilderklärungen unter jeder Grafik verhindern eine Vermischung der Einheiten. Negative Sortino-Werte und Omega unter 1 bleiben im Vergleich sichtbar; unbekannte Verhältnisse werden ausgelassen. Alle Werte beruhen auf derselben lokalen Historie; keine Prognose oder unabhängiger Backtest.

### Drei Zeitfenster, Umschichtungsbudget und gemeinsames Diagrammlayout (12.12.2026)

Insgesamt 35 Methoden. Zwei neue Ansätze verwenden die bestehende lokale Analyseumgebung ohne weitere Bibliotheken:

- Minimum-Risiko über drei Zeitfenster: Die gemeinsamen Tagesrenditen werden chronologisch in drei nach Beobachtungszahl möglichst gleich große, nicht überlappende Abschnitte zerlegt. Jeder Abschnitt erhält eine eigene Ledoit-Wolf-Kovarianz, annualisiert mit 252. Minimiert wird die größte der drei Portfoliovarianzen unter Vollinvestition, nicht negativen Gewichten und Positionsgrenze. Mindestens 60 Tagesrenditen (61 Kurstage) sichern mindestens 20 Beobachtungen je Fenster. Zeitfenster sind keine automatisch erkannten Marktregime; die Lösung garantiert keine Stabilität in unbekannten Phasen.
- Renditemaximum mit Umschichtungsbudget: Maximiert die arithmetische Jahresrenditeschätzung unter 0,5 × Summe(abs(w−w_ist)) ≤ Budget sowie Vollinvestition, nicht negativen Gewichten und Positionsgrenze. Budget 0–100 %, Standard 10 %. Eine vollständig bewertete Ist-Auswahl mit positivem Depotwert ist erforderlich. Ist die Positionsgrenze innerhalb des Budgets nicht erfüllbar, wird dies ausdrücklich gemeldet. Keine Gebühren-/Steueroptimierung oder Handelsausführung.

Die drei Fenstermodelle werden für die Ergebnisansicht beziehungsweise die neue Fenstermethode erzeugt. Der Methodenvergleich bewertet danach alle Zielgewichte mit denselben drei Modellen; sie werden nicht für jedes Verfahren erneut geschätzt. Pro Fenster werden tatsächlicher Zeitraum und Beobachtungszahl angezeigt. Der zusätzliche Risikovergleich verwendet eine gemeinsame Jahresschwankungsskala und drei gleichbleibende Fensterfarben. Das Umschichtungsdiagramm zeigt eine feste 0–100-%-Skala mit Budgetmarkierung. Die Markierung bindet ausschließlich die neue Budgetmethode; andere Methoden dürfen darüber liegen. Ohne Istbewertung entfällt diese Grafik.

Einheitliches Layout aller Optimierungsdiagramme: zweispaltiges Raster für Kennzahlenkarten, volle Breite für umfangreiche Verlauf-/Punktgrafiken, einspaltig unter 1000 Pixeln. Gleiche Kartenrundung, Innenabstände, Überschriften, Skalenmetadaten und Erklärungsflächen. Das gemeinsame Jinja-Makro `neu/_optimization_charts.html` rendert Verlust-, Verhältnis- und Wachstumskarten mit demselben Balkenraster und Zahlenlayout. Lange Kennzahlenlisten haben einen eigenen fokussierbaren Scrollbereich (maximal 440 Pixel), während die Erklärung darunter sichtbar bleibt. Farben folgen den bestehenden Hell-/Dunkel-Variablen; negative Werte und unterschiedliche Einheiten werden weiterhin korrekt dargestellt. Die Hauptseite bleibt separat scrollbar.

Prüfvorschauen werden ausschließlich mit synthetischen Kursen und isoliertem Web-Testprofil erzeugt. HTML, lokale Styles und Headless-Edge-Screenshots liegen gitignoriert unter `tmp/optimization-review/` im V10-Paket. Echte Depots oder Kontodaten werden dafür nicht verwendet.

### Methodenauswahl über Themen-Tabs (12.12.2026)

Die 35 Verfahren unter `/neu/optimierung` sind auf fünf Reiter verteilt: Rendite & Risiko (9), Verluste (12), Streuung (8), Depot & Umschichtung (3), Kennzahlen & Wachstum (3). Jede Methode ist genau einer Gruppe zugeordnet. Innerhalb des Reiters wählen native Radiokarten die Methode; der technische Formularwert `method` bleibt derselbe. Die gewählte Methode steht zusätzlich als Text unter der Auswahl.

Ein Tabwechsel stellt die zuletzt gewählte Methode dieses Reiters innerhalb der aktuellen Seitenansicht wieder her; beim ersten Öffnen einer Gruppe wird deren erste Methode ausgewählt. Die Radioauswahl bestimmt beim Laden und nach Berechnungsfehlern den aktiven Reiter. Pfeiltasten wechseln die Tabs mit Fokus, Pos1/Ende erreichen ersten/letzten Reiter. ARIA-Tablist, Tabpanels, markierter aktiver Reiter und ein live aktualisierter Auswahltext unterstützen Tastatur und Screenreader. Auf schmalen Ansichten scrollt die Tab-Leiste horizontal; die Methodenkarten wechseln von drei auf zwei beziehungsweise eine Spalte.

Progressive Erweiterung ohne Bibliothek: Ohne JavaScript bleiben sämtliche Gruppen als normale Abschnitte mit einer einzigen nativen Radioauswahl sichtbar. Mit JavaScript ist nur die aktive Gruppe sichtbar. Die Wahl pro Tab wird nur im Seitenspeicher gehalten, nicht als neue serverseitige Präferenz gespeichert. Gruppenwechsel und Methodenwahl lösen keine Berechnung oder Schreibaktion aus. Die Analyseparameter und Berechnungsschnittstelle bleiben unverändert.


### EWMA und zusätzliche CVaR-Verfahren (12.12.2026)

Drei zuvor beauftragte Ergänzungen erweitern die 35 Methoden auf 38: EWMA-Minimum-Volatilität, Kelly mit CVaR-Tageslimit und minimaler CVaR mit Umschichtungsbudget. Die EWMA-Kovarianz verwendet normierte exponentielle Beobachtungsgewichte mit gewichteter Zentrierung und Stichprobenkorrektur durch Division durch 1−Summe(gewicht²). Halbwertszeit 1–5000 Kurstage, Standard 63; effektive Beobachtungszahl 1/Summe(gewicht²). Die allgemeine Vergleichsschwankung bleibt Ledoit-Wolf; EWMA-Schwankung wird separat ausgewiesen.

Kelly maximiert mittleres logarithmisches Tageswachstum unter einem empirischen CVaR-Tageslimit (Standard 1 %, Bereich 0–100 %) beim bestehenden Konfidenzniveau. CVaR mit Umschichtungsbudget minimiert CVaR unter halber absoluter Gewichtsänderung zur bewerteten Ist-Auswahl. Die Budgetkurve berechnet 0, 5, 10, 20, 40 und 100 % sowie das gewählte Budget. Unzulässige Punkte enthalten Fehler und unbekannte Werte, keine künstlichen Nullen. Die ausgewählte Lösung wird wiederverwendet. CVaR verwendet anteilige Randbeobachtungen; negative Werte bleiben erhalten. Szenarioverfahren sind auf 5000 gemeinsame Tagesrenditen begrenzt.

Vier ergänzende Karten zeigen EWMA-Beobachtungsgewichte, Standard-/EWMA-Risiko, CVaR gegen logarithmisches Wachstum und den erreichbaren CVaR nach Budget. Jede Grafik verwendet den vorhandenen Kartenrahmen, Themenfarben und eine Erklärung unter der Grafik. Die beiden Minimum-Volatilitäts-Gewichtungen und exakte Kurvenwerte sind als Tabellen zugänglich.

### Individuelle Risikobudgets, Depotnähe und robuster CVaR (12.12.2026)

Insgesamt 41 Methoden in fünf Gruppen: Rendite & Risiko (10), Verluste (13), Streuung (9), Depot & Umschichtung (5), Kennzahlen & Wachstum (4). Keine neue Bibliothek; bestehende NumPy-/pandas-/CVXPY-Umgebung und CLARABEL werden verwendet. Alle neuen Lösungen sind vollständig investiert, ohne Leerverkäufe und unter der Positionsobergrenze. Buchhaltung, Bestände und tatsächliche Handelsaufträge bleiben außerhalb der Analyse.

- Individuelle Risikobudgets: Je Wertpapier positive relative Vorgaben von 0,01 bis 10000 (Standard 1), auf Summe 1 normiert. Nur gewählte ISINs werden weitergereicht. Beispielsweise ergeben 3:1 die Risikoziele 75:25 %. Minimiert wird 0,5 yᵀΣy − Summe(bᵢ log(yᵢ)) bei y≥0 und yᵢ≤cap·Summe(y); anschließend Normierung auf 100 %. Die Kovarianz wird lediglich skaliert, was die normierte Lösung nicht ändert. Ohne bindende Grenzen folgen die relativen Varianzbeiträge den Vorgaben. Bindende Positionsgrenzen können Abweichungen erzwingen; diese werden gezeigt, nicht als exakte Zielerreichung ausgegeben. Die Balkengrafik stellt Vorgabe, tatsächlichen Risikobeitrag und Kapitalgewicht getrennt mit vorzeichenrichtiger Nullachse dar.
- Depotnähe mit CVaR-Limit: Minimiert (w−w_ist)ᵀΣ(w−w_ist) unter dem empirischen Tages-CVaR-Limit und der Positionsgrenze. Benötigt eine vollständig bewertete Ist-Auswahl. Gleiche gemeinsame Ledoit-Wolf-Kovarianz wie die Tracking-Error-Kennzahl. Eine Zusatzkurve löst verschiedene Limits um den gewählten Wert und zeigt den Umschichtungsanteil dieser depotnächsten Lösungen. Das ist keine Minimierung des Umschichtungsanteils; dessen Verlauf muss nicht monoton sein. Tabelle mit erreichtem CVaR und jährlichem Tracking Error. Nicht lösbare Punkte werden als Kreuze und Fehlereinträge gezeigt, Linien an Fehlern unterbrochen. Das gemeinsame CVaR-Tageslimit gilt für diese Methode und Kelly mit CVaR-Limit.
- Robuster CVaR: Minimiert den höchsten empirischen Tages-CVaR aus drei chronologisch getrennten, nach Beobachtungszahl möglichst gleich großen Fenstern. Jedes Fenster besitzt eigene Schwellen- und Überschreitungsvariablen; negative CVaR-Werte bleiben zulässig. Mindestens 60 Tagesrenditen (61 Kurstage), maximal 5000. Die zurückgegebenen Gewichte werden zusätzlich gegen den empirischen höchsten Fenster-CVaR geprüft. Im Methodenvergleich werden alle Lösungen auf denselben Fenstern bewertet. Die neue Grafik konzentriert sich auf robusten und klassischen CVaR, Gleichgewichtung und gegebenenfalls Ist-Auswahl, im Einzelverfahren auf dessen Ziel. Zeiträume, Beobachtungszahlen und Umfang des schlechtesten Tagesanteils stehen über der Grafik.

Die drei neuen Diagramme verwenden dasselbe Raster, denselben Kartenrahmen und Erklärungsbereich wie die bestehenden Grafiken. Lange Vergleichslisten scrollen innerhalb der Karte; die Erklärung steht darunter. Die neue Limitkurve bleibt auf schmalen Ansichten mit mindestens 640 Pixeln Diagrammbreite intern horizontal scrollbar. Modelle und Beschriftungen trennen tägliche CVaR-Prozente, jährlichen Tracking Error und Risikobeiträge. Alle Ergebnisse sind Berechnungen auf der Optimierungshistorie, keine unabhängigen Backtests, Verlustgarantien oder Kosten-/Steueroptimierung.


### CVaR-Renditemaximum, Mindeststreuung und robuste Fensterrendite (12.12.2026)

44 Verfahren in denselben fünf Gruppen: Rendite & Risiko (12), Verluste (13), Streuung (10), Depot & Umschichtung (5), Kennzahlen & Wachstum (4). Drei Ergänzungen verwenden ausschließlich die bestehende lokale EUR-Kursmatrix und vorhandene Analysebibliotheken:

- Renditemaximum mit CVaR-Limit: Maximiert die arithmetische mittlere Tagesrendite × 252 unter dem gemeinsamen CVaR-Tageslimit, Konfidenzniveau, nicht negativen Gewichten, Vollinvestition und Positionsgrenze. Der vorhandene empirische CVaR verwendet einen anteiligen Randbeobachtungstag und kann negativ sein. Limit 0–100 %, Standard 1 %, Szenariogrenze 5000 Tagesrenditen. Das Limit gilt jetzt für Kelly, Depotnähe und Renditemaximum mit CVaR-Limit. Eine kleine Kurve löst verschiedene Limits um den gewählten Wert; Fehler werden als unbekannte Werte erhalten und Linien an diesen Punkten unterbrochen. Der gewählte Punkt verwendet die bereits berechnete Lösung. Referenzquadrate zeigen tatsächlichen CVaR und Renditeschätzung der Ist-Auswahl beziehungsweise Gleichgewichtung, während die Kreis-x-Koordinate das zulässige CVaR-Limit bezeichnet. Die Tabelle nennt den tatsächlich erreichten CVaR.
- Minimum-Volatilität mit Mindeststreuung: Minimiert wᵀΣw mit der gemeinsamen Ledoit-Wolf-Kovarianz zusätzlich unter Summe(w²) ≤ 1 / minimum_effective. Neuer Parameter `minimum_effective`, Standard 2, Dezimalwerte zulässig, Bereich 1–80 und für diese Methode höchstens die Anzahl gewählter Wertpapiere. Fehlende Erfüllbarkeit wird ausdrücklich gemeldet; andere Methoden im Vergleich können bei einer für die Auswahl zu hohen Mindestzahl weiterlaufen. Bei Mindestzahl = Anzahl Wertpapiere ist nur die Gleichgewichtung möglich; sie wird analytisch berechnet. Die normierten Gewichte werden anschließend erneut auf Konzentration und Grenzen geprüft. Die effektive Positionszahl misst Kapitalgewichtskonzentration, keine Branchen-/Emittentenstreuung. Eine Kurve zeigt minimale Schwankung für sechs gleichmäßig verteilte Vorgaben zwischen 1 und der Auswahlgröße sowie die gewählte Vorgabe. Tatsächliche effektive Zahl zusätzlich in der Tabelle. Eine zweite Karte vergleicht Kapitalgewichte mit/ohne Mindeststreuung und gegebenenfalls Istgewichte.
- Robuste Rendite über drei Zeitfenster: Die gemeinsamen Tagesrenditen werden chronologisch in drei nicht überlappende, nach Beobachtungszahl möglichst gleich große Abschnitte zerlegt. Ein lineares Modell maximiert z bei annualisiertem arithmetischem Renditemittel jedes Fensters ≥ z sowie den üblichen Gewichtsgrenzen. Mindestens 60 Tagesrenditen (61 gemeinsame Kurstage); mindestens 20 Tagesbeobachtungen je Fenster. Auch z darf negativ sein. Numerische Nachprüfung gegen die tatsächlichen Fenstermittel. Im Methodenvergleich werden alle Lösungen auf denselben Fenstern bewertet. Die Grafik stellt robuste Rendite, gewöhnliches Renditemaximum, Gleichgewichtung und gegebenenfalls Ist-Auswahl gegenüber; im Einzelverfahren dessen Ziel und verfügbare Referenzen.

Vier zusätzliche Grafiken im vorhandenen Kartenlayout: CVaR-Limit gegen Renditeschätzung, Mindeststreuung gegen Schwankung, zugehörige Kapitalgewichte und Renditeschätzungen je Fenster. Hell-/Dunkel-Farben, fokussierbare interne Scrollbereiche, gemeinsame Skalen je Grafik, Zahlenwerte und Bilderklärungen unter jeder Figure bleiben erhalten. Nicht negative Schwankungsachsen beginnen bei null; negative Renditen und Referenz-CVaRs bleiben vorzeichenrichtig sichtbar. Kurven verbinden nur berechnete Nachbarpunkte. Annualisierte arithmetische Mittel werden ausdrücklich von tatsächlich erzielten Zeitfensterrenditen mit Zinseszins unterschieden. Keine neue Bibliothek, keine Bestandsänderung, Handelsausführung oder Kosten-/Steueroptimierung. Alle Ansichten sind Rechnungen auf der Optimierungshistorie, keine unabhängigen Backtests oder Prognosegarantien.


### Separate Desktop-GUI zur Dokumentablage (12.12.2026)

`start_dokument_sortierer.bat` startet eine unabhängige Tkinter-Oberfläche für lokale PDF-Archive. Die Anwendungsschicht `application/document_sorter.py` enthält Zuordnungsdaten, lesende Vorschau und nicht überschreibende, inhaltsgeprüfte Kopien. `infrastructure/document_classifier.py` kapselt ausschließlich die bestehende portman-parsers-Registry und PDF-Extraktion. Die Oberfläche `document_sorter_gui.py` enthält keine eigenen Bankparser oder Finanzregeln und öffnet keine Kontodatenbank. Quelle standardmäßig Desktop/history; Zielstruktur Bankdokumente/Bank/Dokumenttyp/Dokumentjahr. Originalerhalt, manuelle Korrekturen und unbekannte Zuordnungen sind Teil des Ablaufs. Bedienung und Datumsregeln stehen in `docs/DOKUMENT_SORTIERER.md`, Prüfstand separat in TASKS.


### Wiederholte Dokumentablage (12.12.2026)

Der Dokument-Sortierer verwendet den Anwendungsvertrag `CopyJournal` und den Adapter `infrastructure/document_sorter_journal.py` für abgeschlossene Kopien. Das getrennte Protokoll im Zielarchiv speichert Inhaltskennungen und relative Zielpfade, keine PDF-Texte. Beim nächsten Einlesen werden Quelle und tatsächliche Zielkopie inhaltlich geprüft und erledigte Originale vor dem Parser übersprungen. Ein lesender Archivindex berücksichtigt ältere Kopien ohne Protokoll. Unvollständige Kopien werden nicht als erledigt gespeichert; fehlende oder geänderte Ziele und Quellen bleiben bearbeitbar. Die Vorschau bleibt lesend und meldet den Überspringzähler; das echte Kontodatenbankschema bleibt unberührt.


### Dokument-Sortierer: parallele Vorschau und reversible Ablage (12.12.2026)

`inspect_many` bündelt Hash-/Journal-Prüfungen, analysiert gleiche Inhalte einmal und verwendet für größere neue Stapel bis zu vier isolierte PDF-Leseprozesse. Der Datenvertrag `DuplicateDocument` verknüpft identische Quelldateien beziehungsweise eine geprüfte Archivkopie. Bereits kopierte Originale werden ohne PDF-Neuanalyse als Duplikate angezeigt. Expliziter Duplikat-Knopf und Rechtsklick „Löschen“ verschieben nach dublikate beziehungsweise gelöscht unterhalb der Quelle; Metadatenzuordnung ist für das reine Verschieben nicht nötig. Duplikat-Verschieben verlangt eine erneut geprüfte verbleibende Kopie außerhalb beider Ablageordner. Verschiebungen überschreiben keine alten Zieldateien und berücksichtigen Dateisystemwechsel. Beide Ablageordner werden bei jedem Scan einschließlich Neustart ausgeschlossen. Es gibt keine endgültige Löschfunktion. Geänderte Quellen und ungültig gewordene Referenzen bleiben prüfpflichtig. Aktuelle Bedienung, Performancegrenzen und Erkennungsregeln stehen in DOKUMENT_SORTIERER, Prüfungen und gemessene Zeiten in TASKS.


### Einstellungen der Dokumentablage (12.12.2026)

Der eigenständige Sortierer speichert Quelle, Zielbasis und Rekursionsoption über den Anwendungsvertrag `SorterSettingsStore`. Ein JSON-Infrastrukturadapter schreibt benutzerbezogen und atomar außerhalb der Dokumentarchive. Die GUI lädt beim Start, speichert Änderungen verzögert und sichert den Zustand beim Schließen. Fehler führen zu sichtbaren Meldungen und erhalten bereits gespeicherte Werte; ein Programmstart startet keine Dateiaktion. Details und Pfad stehen in DOKUMENT_SORTIERER, Prüfungen in TASKS.


### Aktuelle Vorschau-Regel für vorhandene Kopien (12.12.2026)

Gemäß jüngster Nutzerentscheidung blendet die GUI bereits erfolgreich kopierte, weiterhin inhaltsgleiche Originale beim Einlesen vollständig aus und zählt sie nur im Status. Dies ersetzt die vorübergehende Anzeige als Archiv-Duplikate. Die Prüfung findet vor PDF-Analyse statt; neue und geänderte Inhalte bleiben sichtbar, ebenso Duplikate unter noch nicht kopierten Quellen. Die bisherigen Sicherheitsprüfungen, Einstellungen und Ausschlüsse für dublikate/gelöscht gelten weiter.


### Kontextaktionen der Dokumentvorschau (12.12.2026)

Das Rechtsklick-Menü enthält „Löschen“ für das bestehende reversible Verschieben nach gelöscht und „Zeile kopieren“ für tabulatorgetrennten Text aller Tabellenwerte in der Zwischenablage. Rechtsklick auf eine bereits ausgewählte Zeile erhält die Mehrfachauswahl; Löschen verarbeitet alle markierten Quellen. Rechtsklick außerhalb der Auswahl wählt nur die angeklickte Zeile aus. „Zeile kopieren“ bezieht sich weiterhin auf die angeklickte Zeile und führt keine Dateiaktion aus.
