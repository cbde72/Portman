# Logisches Datenmodell 0.1

Die versionierten SQLite-Migrationen 0001–0003 bilden einen Persistenzprototyp, aber keinen produktiv freigegebenen Gesamtservice. Migration 0003 ergänzt den Kontext von Instrumentkennungen und kennzeichnet Eröffnungen ausdrücklich als manuelle Startbestände; bereits versionierte Migrationen werden nicht nachträglich geändert.

| Entität | Schlüssel/Beziehungen und Inhalt |
|---|---|
| Konto | stabile ID; Geld-/Bestandskonto, Unterart, Institut, Währung bei Geldkonto, Referenzkonto optional, aktiv, Revision |
| Kontokennung | Konto-ID, Typ, Kontext, Kennung; kein globales UNIQUE auf Nummern |
| Instrument | stabile ID, Name, Anlageart; ISIN/WKN soweit vorhanden |
| Instrumentkennung | Instrument-ID, Anbieter/Börse/Netzwerk und Kennung |
| Eröffnungsbestand | eigener Vorgang und bestandswirksame Position am Stichtag; Herkunft `manual`, Umfang `starting_balance`; bei Mengen optional ein Anschaffungslot mit bekanntem oder unbekanntem Kostenstatus |
| Vorgang | ID, Typ, Datum, Originaltext, Revision, Vollständigkeit, Korrektur-/Stornobezug |
| Position | Vorgang-ID und Konto-ID; entweder Geld/Währung oder Menge/Instrument; Wirksamkeitsdatum |
| Betragskomponente | Positions-/Vorgangsbezug, Art, Betrag/Währung; erklärt Geldfluss, keine zweite Saldenwirkung |
| Dokument | ID, eindeutiger SHA-256, Originalname, relative Ablage |
| Vorgangsbeleg | n:m Vorgang–Dokument; Seite/Eintrag, Quellenrolle |
| Import | ID, Zeitpunkt, Status; n:m Dokumentverarbeitung mit Parser-/Schemaversion |
| Importbeitrag | Import-ID, Ziel/Feld, typisierte Erstellung/Ergänzung/Verknüpfung, Quellenunterstützung, nötiger Vorher-Wert |
| Operation | request_id, Eingabehash, Abschlussbericht; transaktionaler Wiederholungsschutz |
| Änderungsprotokoll | Append-only `manual_change_log`; gemeinsame Datenrevision, UTC-Zeit, optionale Akteur-/Gerätekennung, Entität, Aktion und JSON-Vorher/Nachher; ohne Buchungs-FK für Erhalt bei Rücknahme |
| Bestandsindex | Konto/Währung oder Konto/Instrument, Änderungstag, kumulierter Wert, gemeinsame Revision |
| Steuerbezug | Bank-/Inhaberbezug; n:m Konten, keine Gruppierung allein anhand Bankname |
| Freistellungsauftrag | Steuerbezug, Steuerjahr, Gültigkeit, Betrag, Revision; historische Änderungen erhalten |
| Verbrauchsbeleg | Einzeländerung oder kumulierter Stand, Stichtag, Steuerjahr, Betrag/Bedeutung, Importherkunft |
| Festgeld | Konto-ID, Beginn, Fälligkeit, vereinbarter Zinssatz |

CHECK: Geld-/Mengenfelder schließen sich gegenseitig aus. Fremdschlüssel aktiv. Keine Dokument-Löschkaskade auf gemeinsam belegte Vorgänge. Konten mit Historie deaktivieren. Keine JSON-Parserdumps oder Volltextarchive im Kern.

### V10-11: Stammdaten und Eröffnungsbestände

Konten werden über die bestehenden `AccountInput`-/`Account`-Verträge angelegt und mit erwarteter Revision geändert. Die Eingabe ist ein vollständiger Datensatzstand, kein PATCH: gewünschte Kennungen müssen bei einer Änderung vollständig übermittelt werden; eine leere Liste entfernt Kennungen. Erlaubt sind Geldkonten (`checking`, `savings`, `fixed_term`, `settlement`) mit Kontowährung und Bestandskonten (`depot`, `crypto`) ohne Kontowährung. Ein Referenzkonto muss ein Geldkonto sein; ein bereits referenziertes Geldkonto kann nicht in ein Bestandskonto umgewandelt werden. Historische Konten bleiben per Soft-Deaktivierung samt Bezügen auffindbar.

Instrumente erhalten stabile IDs; weder Name noch Ticker identifizieren ein Instrument allein. ISIN/WKN sind optionale Standardkennungen. Weitere Kennungen werden mit Anbieter, Typ, Kontext und Wert gespeichert. Migration 0003 führt das Kontextfeld ein; historische Kennungen erhalten die dokumentierten Platzhalterkontexte `standard` oder `unspecified`, bis sie gezielt belegt werden.

Eine manuelle Eröffnung speichert genau eine Geld- oder Mengenposition. Sie erzeugt keinen Kauf, keine frühere Erwerbshistorie und keine erfundene Gegenbuchung. Ein bekannter Anschaffungszeitpunkt und bekannte Kosten bleiben als Lot-Metadaten erhalten; unbekannte Kosten werden als SQL-NULL/`None` mit Status `unknown` gespeichert. Stichtag und `source_kind="manual"` sowie `history_scope="starting_balance"` kennzeichnen Herkunft und Bedeutung.

Stammdaten- und Buchungsschreibvorgänge erhöhen `app_state.data_revision` transaktional. Eröffnungen und allgemeine Ereignisschreibungen bauen die berührte Konto-/Anlage-Reihe im selben Schreibvorgang neu auf; bei rückdatierten Positionen werden alle späteren Änderungstage dieser Reihe neu berechnet. Commit aktualisiert berührte Reihen und Rücknahme baut aus den verbleibenden Positionen neu auf. `get_overview` gibt nur Indexwerte der aktuellen gemeinsamen Datenrevision aus; ein veralteter Index ergibt `STALE_REVISION` statt eines scheinbar aktuellen Bestands.

## Vier Referenzfälle

`Positionen` sind die einzigen bestandswirksamen Werte. `Betragskomponenten` (Brutto, Steuer, Handelswert, Gebühr) erklären diese Positionen, erzeugen aber keine zweite Bewegung. Beträge und Mengen sind vorzeichenbehaftete Dezimalwerte; fehlende Angaben sind `unknown`/`None`, nie ein stilles `0`.

| Fall | Pflichtangaben und Positionen | Betragsdetails, Zuordnung und Sollbestand |
|---|---|---|
| Kauf | Instrument, Depot, Stückzahl, Geldkonto, tatsächlicher Geldabgang und Währung. Depotposition `+‹n› Stück`; Geldposition `‹Betrag›`. | Handelswert `‹Betrag›`, Gebühr `‹Betrag›` erklären zusammen denselben Geldabgang. Konto und Instrument sind explizit zugeordnet; Gebühr ist keine zusätzliche Position. Bei Start Depot `5`, Geld `‹Betrag›`: danach Depot `7`, Geld `‹Betrag›`. |
| Ausschüttung | Empfängerkonto, Währung und tatsächlich gutgeschriebener Nettobetrag `‹Betrag›`. | Brutto `‹Betrag›`, Steuer `‹Betrag›` sind Details, nicht weitere Bewegungen; `10 − 2 = 8`. Bei Start `‹Betrag›`: danach `‹Betrag›`. Wertstellungs-/Buchungstag steuert den Geldbestand. |
| Eigener Geldtransfer | Zwei eigene, zugeordnete Geldkonten gleicher Währung und bestätigte Beträge `‹Betrag›`/`‹Betrag›`. | Ein Transfer mit zwei Positionen. Giro `‹Betrag›` und Tagesgeld `‹Betrag›` werden zu `‹Betrag›` und `‹Betrag›`; die Summe bleibt `‹Betrag›`, externer Zufluss `‹Betrag›`. |
| Depotübertrag | Eigenes Quell-/Zieldepot, Instrument, übertragene Menge `‹n› Stück` und bestätigte Seite(n). | Quellposition `−2`, Zielposition `+2`; die Anschaffungstranchen wechseln unverändert mit. Start Depot A `8`, Depot B `1`: danach `6` und `3`. Einstandskosten und ursprüngliche Erwerbsdaten sind Lot-Metadaten, keine neue Geldbewegung. |

### Pflicht, optionale und unbekannte Angaben

- Kauf: Instrument, Depot, Menge und belegte Geldposition mit Währung sind für einen vollständigen Fall Pflicht. Handelsdatum steuert die Mengenposition; Bank-Wertstellung/gebuchter Tag steuert die Geldposition. Handelswert und Gebühr sind optionale, jeweils separat belegte Details, hier beide bekannt. Fehlt ein Detail, bleibt es unbekannt; aus einem Geldabgang wird keine Gebühr erraten.
- Ausschüttung: Empfängerkonto, Währung, tatsächlich belegter Nettogeldfluss und dessen Wertstellung sind Pflicht. Das ausschüttende Instrument wird zugeordnet, wenn der Beleg es identifiziert; sonst bleibt es unbekannt. Brutto, Abzüge/Steuern, Ex-Tag und Zahltag sind optionale Fakten; bekannte Brutto-/Steuerwerte dürfen den Nettoposten erklären, aber nie zusätzlich saldiert werden. Ein unbekannter Steuerwert ist nicht `0`. Eine Jahres-/Steuerbescheinigung ergänzt Evidenz, erzeugt keine weitere Ausschüttung.
- Eigener Transfer: beide eigenen Konten, Währung und jeder tatsächlich bestätigte Beinbetrag sind Pflicht für einen vollständigen Transfer. Wertstellung je Bein bleibt erhalten; abweichende Tage ändern die Zusammengehörigkeit nicht. Referenz, Verwendungszweck und Gebühren sind optionale Details. Eine nur bestätigte Seite ist ein unvollständiger Transfer: fehlende Gegenbuchung bleibt unbekannt und wird nicht als null oder angenommene Gegenseite gespeichert.
- Depotübertrag: Instrument, Quell-/Zieldepot, bestätigte Stückzahl und Buchungstag je bestätigter Seite sind Pflicht für den jeweils bekannten Beinposten. Anschaffungsdatum, Menge und historische Gesamtkosten je Lot werden unverändert mitgeführt, soweit belegt. Fehlende Gegenseite erzeugt keinen Gegenposten; unbekannte Anschaffungskosten bleiben `None`, nicht `‹Betrag›`. Kostenwährung und Referenzen sind optional, sofern belegt.

### Belege, Importreihenfolge und Rücknahme

Jeder Importbeitrag stützt gezielt Fakten/Positionen und bleibt mit Import-ID, Dokument und Herkunft verknüpft. Belege werden als Evidenz an denselben wirtschaftlichen Vorgang angehängt, nie als Anlass für eine zweite identische Position. Die Testdaten enthalten für jeden Fall einen primären Beleg plus Bestätigungsbeleg. Ein zweiter Beleg, der nur einen bestehenden Vorgang bestätigt, fügt ausschließlich Evidenz hinzu. Zusammenführen muss kommutativ sein: dieselben Belege in anderer Importreihenfolge ergeben dieselben Positionen, Komponenten und Lots.

Rücknahme entfernt nur die Beiträge der ausgewählten Import-ID. Eine Position/Fakt bleibt erhalten, wenn ein verbleibender Beleg denselben Fakt stützt; andernfalls wird er unbekannt bzw. der zugehörige Importbeitrag entfernt. Ein Vorgang mit verbleibender Evidenz bleibt bestehen. Manuelle Änderungen haben eigene Herkunft und bleiben bei Rücknahme älterer Importe erhalten. Das gilt auch für Ergänzungen an Kosten, Kontenzuordnung und Text; ein alter Vorher-Wert darf sie nicht zurücksetzen.

Zusatzfälle, ebenfalls synthetisch getestet:

- Eine tatsächlich belastete Transfergebühr von `‹Betrag›` ist eine zusätzliche Geldposition `‹Betrag›` auf dem belasteten Konto, mit optionalem Gebühren-Detail als Erklärung. Bei Start Giro `‹Betrag›`/Tagesgeld `‹Betrag›` und später gebuchter Gebühr beträgt der Endstand Giro `‹Betrag›`/Tagesgeld `‹Betrag›` (Gesamt `‹Betrag›`). Die kombinierte Wirkung ist Giro `‹Betrag›`, Tagesgeld `‹Betrag›`; die Gebühr wird als eigener verknüpfter Geldvorgang mit eigenem Wertstellungstag geführt.
- Zwei übertragene Lots bleiben getrennt: je `‹n› Stück`, Anschaffungsdaten `‹Datum›` und `‹Datum›`, historische Gesamtkosten `‹Betrag›` und `‹Betrag›`. Menge, Datum, Kosten und Kostenwährung werden nicht neu datiert oder neu bewertet.
- Ein Übertragsbeleg mit nur Depot-A-Abgang `−‹n› Stück` bucht nur diese bestätigte Seite und kennzeichnet den Vorgang unvollständig. Bei bekanntem Depot-A-Bestand `8` wird daraus `6`; ein bekannter Depot-B-Bestand `1` bleibt `1`. Der Gegenposten für Depot B bleibt unbekannt (nicht `0`); ein Depotbestand wird nicht durch das Fehlen dieses Belegs überschrieben. Fehlende Anschaffungskosten bleiben unbekannt.
- Ein zweiter Beleg zur Bestätigung eines vorhandenen Kaufs erzeugt null zusätzliche Geld-/Mengenpositionen. Entfernt man den Import, der den Vorgang angelegt hat, bleibt er erhalten, wenn der verbleibende Beleg dieselben Felder stützt.
- Eine tatsächliche spätere Steuererstattung (Testbetrag `‹Betrag›`) ist ein neuer Geldvorgang am späteren Wertstellungstag, verknüpft mit der Ausschüttung. Bei Start `‹Betrag›` ergeben Nettozahlung `‹Betrag›` und Erstattung `‹Betrag›` den Endstand `‹Betrag›`; die Erstattung ändert die ursprüngliche Nettozahlung nicht rückwirkend.

### Teilüberträge und Anschaffungskosten

Die belegten Anschaffungstranchen bestimmen die Zuordnung eines Teilübertrags. Eine Tranche wird nur dann geteilt, wenn der Beleg sie eindeutig identifiziert; es gibt keine stillschweigende FIFO- oder Durchschnittskostenannahme. Innerhalb der bekannten Tranche werden die Anschaffungskosten proportional zur übertragenen Menge aufgeteilt. Das ursprüngliche Anschaffungsdatum und die Kostenwährung bleiben für übertragene und verbleibende Anteile erhalten. Für jede Tranche gilt exakt: übertragene Menge plus Restmenge = ursprüngliche Menge und übertragene Kosten plus Restkosten = ursprüngliche Kosten.

Beispiel: Von einer Tranche mit `‹n› Stück` und `‹Betrag›` historischen Gesamtkosten werden `‹n› Stück` übertragen. Der Anteil beträgt `103 × 3 / 10 = ‹Betrag›`; im Quelldepot bleiben `‹n› Stück` und `‹Betrag›`. Bei mehreren Tranchen wird diese Berechnung je ausdrücklich zugeordneter Tranche durchgeführt, nicht über deren Gesamtdurchschnitt.

Alle Zwischenwerte werden ohne Float berechnet. Jeder Teil wird exakt proportional von der aktuellen Resttranche abgezogen; Restkosten sind ursprüngliche Kosten minus Summe aller exakten Teilanteile. Vollständige Auslieferung ergibt exakt die ursprünglichen Gesamtkosten, Rücknahme entfernt die zugehörigen Beiträge und rekonstruiert die vorherige Tranche. Es gibt keine Cent-Restzuweisung auf die letzte Tranche.

Ist die Tranche nicht eindeutig belegt, bleiben übertragene und verbleibende Kostenbasis unbekannt, auch wenn die Depotmenge bekannt ist. Vollständige Rücknahme eines Teilübertrags stellt die ursprünglichen Mengen und Kosten je Tranche wieder her; unabhängige spätere manuelle Änderungen bleiben davon unberührt.

## Bestandsindex

Nur Änderungstage speichern, kumulierte exakte Werte. Rückdatierte Änderung aktualisiert betroffene Reihen ab frühestem geändertem Datum. Persistenz im selben Commit wie Buchungen; Speicherstand mit identischer Revision veröffentlichen. Stichtag per binärer Suche. Rekonstruierbar, kein eigener fachlicher Bestand. Kaltstart lädt Index; keine Summierung aller Buchungen pro Klick. Ziel: p95 unter 50 ms lokal warm; Messung mit 100.000 Positionen. Fernzugriff benötigt kleinen Nachbarcache und gebündelte Aufrufe.

Die V10-09-Migration enthält `balance_index` mit eindeutiger (Konto, Währung/Instrument, Stichtag)-Identität, exakter Dezimal- bzw. rationaler Wertspalte, Vollständigkeit und `data_revision`. `put_balance_index()` akzeptiert nur die in `app_state` aktuell veröffentlichte Revision. Das ist kein Nachweis, dass Buchungen und Index bereits atomar gemeinsam gepflegt oder alle Indexzeilen revisionsgleich gehalten werden; dafür fehlt der vollständige Anwendungs-/Indexservice. Die bestehende Testinfrastruktur initialisiert für jede Prüfdatenbank eine isolierte gemeinsame Revision.

**Depot-Reportbestände (V10-77/78):** Migration 0020 speichert bestätigte Depotreport-Positionen separat von `events` und `positions`; damit entstehen keine synthetischen Kauf-/Verkaufsbuchungen. `depot_report_snapshot_sources` hält mehrere Importherkünfte derselben Datei/Snapshot-ID fest. Rücknahme entfernt nur die ausgewählte Herkunft und räumt den Reportbestand erst nach der letzten Quelle weg. Der Stichtagsbestand ist die Basis; die Fortschreibung liest Differenzen aus `balance_index` an Report- und Abfragedatum statt alle Buchungen neu zu summieren. Nicht belegte Reportvollständigkeit bleibt `false`, deshalb werden fehlende Instrumente nicht als Nullposition angelegt.

## Freistellung

Auftrag manuell; Verbrauch importiert. Kumulierte Stände und enthaltene Einzelverbräuche nicht addieren. Korrekturen können Verbrauch senken. Fehlend ist unbekannt. Rücknahme entfernt nur Importbeiträge. Quellenstichtag sichtbar. Keine Steuerrechtsberechnung und keine zusätzliche Geldbuchung für reinen Freistellungsverbrauch.

## Exakte Zahlenrepräsentation (V10-05)

Die Rechenregel ist entschieden; die erste SQLite-Migration setzt sie als Prototyp um, noch ohne produktive Freigabe:

- **Belegte Originalbeträge und -mengen:** kanonische endliche Dezimalstrings ohne Exponent und ohne feste Stellenbegrenzung, z. B. `0.000000000000000001` oder `1000000000000000000000000000000`. Kanonisierung entfernt nur numerisch redundante Nullen; Beleg und Originaltext bleiben als Herkunft erhalten. SQLite `REAL` und Float sind ausgeschlossen.
- **Intern berechnete Kostenanteile:** normalisierte rationale Werte `Zähler/Nenner` mit beliebig großen Ganzzahlen und positivem, gekürztem Nenner, z. B. `100/3`. Persistenzkandidat ist ein kanonischer TEXT-Wert `num/den`, nicht SQLite-INTEGER. `RationalAmount` implementiert eine unabhängige Integer-Rechenvariante. Die vorhandenen Golden-Referenzen verwenden Python `Fraction` als unabhängigen Vergleichsmaßstab und bestimmen nicht selbst das Speicherformat.
- **Summen und Teilüberträge:** Original-Dezimalwerte werden verlustfrei in rationale Rechenwerte überführt. Der Anteil je Tranche ist `Kosten × übertragene_Menge / aktuelle_Menge`; Restkosten ergeben sich exakt als Originalkosten minus alle übertragenen Anteile. Wiederholte Teilungen, vollständige Auslieferung und Rücknahme erhalten Menge und Gesamtkosten exakt. Es wird keine Rest-Cent-Zuweisung vorgenommen.
- **Suche und Bereichsfilter:** Originalwerte nutzen die indizierte `PORTMAN_DECIMAL`-Collation; berechnete rationale Werte die `PORTMAN_RATIONAL`-Collation mit exaktem Kreuzproduktvergleich. Jede Datenbankverbindung muss die jeweilige Collation registrieren. Tests belegen die Indexnutzung für Gleichheit und Bereich.
- **Gerundete Anzeige:** erst am Darstellungsrand, nach sämtlichen Berechnungen. Fiatbeträge werden auf die Minor-Unit der Währung mit `ROUND_HALF_UP` gerundet (`EUR`: zwei Stellen); Mengen werden exakt angezeigt. Gerundete rationale Teilkosten sind als Näherung zu kennzeichnen. Summen werden aus exakten Grundwerten addiert und einmal gerundet, nicht aus angezeigten Einzelwerten. So können drei Anzeigen `≈‹Betrag›` zusammen `‹Betrag›` ergeben, während der exakte Gesamtwert `1/‹Betrag›` als `‹Betrag›` erscheint.

### Variantenvergleich mit 100.000 Positionen

Ausführbar in PowerShell mit `$env:PYTHONPATH='src'; .venv\Scripts\python.exe scripts\compare_number_variants.py`. Das Skript baut temporäre SQLite-Dateien samt Index, prüft verlustfreie Abfragen und identische exakte Summen. Datensatz: 100.000 nichtnegative kanonische Beträge mit sechs Nachkommastellen; Bereich ab Position 50.000, Gleichheitssuche nach Position 54.321. Abfragezeit ist Median aus neun Läufen. SQLite-Dateigröße umfasst Tabelle und Index. Aufbauzeit enthält Tabellenerstellung, Index und Inserts; Summenzeit ist eine einzelne exakte Summenberechnung. Keine RAM-Peak-Messung.

Umgebung: Python 3.14.3, SQLite 3.50.4, Intel Core i5-9300H @ 2.40 GHz, 8.45 GB RAM. Laufzeiten in Millisekunden, Speicher in Byte:

| Variante | Präzisionsgrenze/Randfall | Aufbau + Index | Gleichheit | Bereich | Summe 100k | SQLite-Datei |
|---|---|---:|---:|---:|---:|---:|
| Dezimal-TEXT + Collation | verlustfrei für kleine Kryptomengen/große Bestände; `100/3` nicht endlich dezimal | ‹Betrag› | 0,1413 | 0,6723 | ‹Betrag› | 4.333.568 |
| SQLite-INTEGER, Skala `10^6` | klein/schnell im Bereich; lehnt 18 Stellen ab, `10^30` überläuft | ‹Betrag› | 0,0735 | 0,6255 | 61,11 | 3.076.096 |
| Rationale `num/den`-TEXT + Collation | exakt auch für `100/3`; größeres Indexformat, langsamere Summen | ‹Betrag› | 0,1062 | 0,7259 | ‹Betrag› | 5.619.712 |

Die Messung enthält keinen RAM-Peak und ist kein allgemeiner Performance-Freigabenachweis. Sie modelliert eine lokale synthetische Verteilung; Kaltstart, Kontenfilter und Bestandsindex sind nicht enthalten. Feste INTEGER-Skalierung ist im homogenen Test rund 29 % kleiner und bei Suche/Summe schneller, erfüllt aber nicht gleichzeitig Kryptopräzision und große Bestände. Rationale Speicherung ist gegenüber Dezimal-TEXT rund 30 % größer, bleibt im Bereichsfilter unter 1 ms und hält nicht terminierende Kostenanteile exakt. Daher gilt der **Hybrid**: belegte Werte als kanonischer Dezimal-TEXT, berechnete Kostenanteile als normalisiertes rationales `num/den`-TEXT. Rationale Werte sind weniger häufig als gebuchte Positionen.

Das ursprüngliche Variantenbenchmark ist kein p95-Freigabenachweis für Stichtagsblättern. V10-19/20 ergänzen den persistenten Bestandsindex und Stichtagslesepfad; Performancefreigabe bleibt V10-22.

## Weitere offene Freigabepunkte

V10-09 speichert ursprüngliche Anschaffungslots und rationale Zuordnungsanteile in `acquisition_lots`/`lot_allocations`. V10-62/63 ergänzen exakte Kapitalmaßnahmen- und FIFO-Verkaufszuordnungen mit Mengenverbrauch, Kostenherkunft und reversiblen Spin-off-Anteilen. Verkäufe ohne vollständige Lotdeckung oder bekannte Kosten erhalten Prüfhinweise; ein Ergebnis wird nicht geschätzt. V10-64 speichert Fondstyp, exakte Teilfreistellungsquote, Gültigkeitszeitraum und Quelldokument-ID in `fund_characteristics`; der Stichtagslesepfad gibt nur den gültigen belegten Datensatz zurück. V10-16 entfernt Importbeiträge selektiv, erhält gemeinsame/manuelle Evidenz und schützt manuelle Folgeänderungen durch Wertvergleich sowie Quellenherkunft. `operations` trägt eindeutige `request_id` und Eingabehash; Importübernahme und Rücknahme liefern dauerhafte Replayberichte. Der persistente Bestandsindex enthält nur Änderungstage und wird bei Eröffnung, allgemeiner Ereignisschreibung, Commit und Rücknahme in derselben Transaktion aktualisiert bzw. neu aufgebaut. `get_overview` wählt je Stichtag die letzte gültige Zeile pro Konto/Währung oder Instrument; vor einer belegten Eröffnung bleibt der Verlauf unbekannt. Widersprüchliche Belege zu Kosten bleiben prüfpflichtig. Vollständiger Parservertrag und echte Dokumenttypen vor produktiver Implementierung verifizieren.

## SQLite-Schema (V10-09, V10-12 bis V10-15)

`src/portman_v10/infrastructure/migrations/0001_initial.sql` definiert die versionierte Initialstruktur (SQLite mindestens 3.37 für STRICT-Tabellen); spätere Paketaufträge ergänzen versionierte Migrationen. `SQLiteStore.migrate()` wendet DDL und Prüfsumme in einer Transaktion an und verweigert nachträglich geänderte Migrationen. 0004 ergänzt Job-/Dokumentstatus, normalisierte Vorschau und Prüfentscheidungen; 0005 ergänzt den eindeutigen Bankreferenz-/Kontokontext für Events; 0006 speichert Rücknahmepläne mit Datenrevision und expliziter Importauswahl; 0013 hält vorhandene Bestandsreihen für schnelle Stichtagsabfragen separat nach und indexiert die Revisionsprüfung; 0014 ergänzt strukturierte Ereignisfelder `counterparty`/`purpose`, deren Fundstellen-IDs sowie die importbezogenen Evidenzlisten; 0015 speichert Kategorien, exakte Gegenparteiregeln und manuelle/importbezogene Regelvorschläge.

Finanzwerte bleiben kanonisches Dezimal-TEXT; intern berechnete Lotkosten bleiben normalisiertes rationales `num/den`-TEXT. Der Importworkflow speichert Bytes unter intern generierten SHA-256-Pfaden; Browser-/Transport-DTOs erhalten nie Dateipfade. Vorschauen speichern normalisierte Fakten und Quellen. Hashgleichheit beschreibt Dateiidentität. Fachliches Matchen erfolgt ausschließlich bei erkannter Bankreferenz und eindeutigem Kontokontext; Datum/Betrag allein reichen nicht. Identische Käufe ohne diese sichere Referenz bleiben getrennt. Bei bestätigtem Ergänzungsbeleg werden passende Positionen als zusätzliche Herkunftsquelle verknüpft; eine bisher fehlende Position kann mit eigenem Importbeitrag ergänzt werden. Eine abweichende Position gleicher Konto-/Anlage-/Datumsdimension ergibt `SOURCE_CONFLICT` und rollt den Commit zurück. Identische Gebühren-/Steuerkomponenten werden nicht doppelt gespeichert. Diese Positionskonflikte werden noch beim Commit erkannt, nicht vorab in der Vorschau.

`ImportWorkflow` verwendet einen begrenzten Threadpool und öffnet für jeden SQLite-Zugriff eine eigene Verbindung. Fortschritt zählt abgeschlossene Dokumente. Parseraufrufe selbst können nicht sicher unterbrochen werden; ein währenddessen angeforderter Abbruch verwirft deren Ergebnis nach Rückkehr. Jobs im Zustand `queued`/`running` werden beim Neustart als `JOB_INTERRUPTED` fehlgeschlagen markiert; es gibt keinen automatischen Wiederanlauf. Prüfentscheidungen speichern erwartete Vorschau- und Kandidatenrevision sowie Entscheidung getrennt vom Parserfakt. Rücknahme schreibt Feldherkunft auch für anfänglichen Originaltext, Bankreferenz und Gebühren-/Steuerkomponenten; bei gemeinsam belegten Feldern bleibt die ursprüngliche Wertquelle als Provenienzmarke erhalten, bis auch die letzte aktive Quelle entfällt. Eine manuelle Änderung bleibt erhalten, wenn der gespeicherte Wert vom Importwert abweicht.

Der freigegebene Buchungspfad bleibt nur comdirect `wertpapierkauf` (Handler `user.comdirect-ertraege`, Plugin-Version 2.0). Die lokale V10-Umgebung nutzt Parser 0.8.1 / API 0.7 / Schema 1.7.0; `requirements-parser.txt` bleibt bis zur Veröffentlichung auf Remote-Pin 0.7.0. MiFID-Kosteninformation bleibt rein informativ; alle weiteren Handler bleiben `unsupported`. Bewegungen stammen ausschließlich aus `CashMovement`/`SecurityMovement`; Gebühren/Steuern sind erklärende Komponenten ohne zusätzliche Bestandswirkung. `commit_import` prüft request_id-Replay zuerst, danach innerhalb `BEGIN IMMEDIATE` Preview- und globale Datenrevision sowie die Kandidatenentscheidungen. Ereignis, Positionen, Komponenten, Beleglink, Importbeitrag, Operation, Importstatus und Indexänderungen werden gemeinsam geschrieben. `preview_rollback` speichert eine reine Vorschau mit betroffenen Importbeiträgen, Ereignissen, Dokumentlinks, Instrumentherkunft und signierten Indexwirkungen. `execute_rollback` prüft Planrevision und Fremdabhängigkeiten erneut und nimmt Ereignisse/Felder selektiv zurück; Import- und Instrumentherkunftsmarken für noch gemeinsam belegte Datensätze bleiben bis zur letzten aktiven Quelle erhalten. Revision, Beiträge, Bestand und Index sowie Replaybericht werden gemeinsam transaktional geschrieben. Fehler rollen die gesamte Transaktion zurück. Externe Originale werden nicht entfernt. Interne Dateien bleiben erhalten, solange Import-/Jobhistorie auf sie verweist.

Parserintegration, Ablage, Commit, Replay, konkurrierende Writer-Grundlage und Rücknahme sind mit synthetischen PDFs/temporären SQLite-Datenbanken geprüft. Keine autorisierten realen comdirect PDFs lagen vor; das belegt keine historische Layoutqualität. Nur ein Buchungsdokumenttyp ist echte Parserintegration. Nutzerabnahme und unabhängige Abschlussreview sowie differenzierte Ergänzung unbekannter Eventfelder bleiben offen.
