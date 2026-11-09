# Parserauftrag: strukturierte Belegdaten und gezielte Format-Erweiterung

**Zielrepository:** `portman-parsers`
**Auftraggeber-Kontext:** Portman V10
**Bezug:** V10-31, V10-40 und V10-52
**Status:** Arbeitsauftrag zur Übergabe; konkrete zusätzliche Dokumenttypen werden nach Sichtung der Bestandsaufnahme einzeln ausgewählt.

## 1. Ziel

Erweitere den Parservertrag so, dass V10 Informationen verwenden kann, die bisher höchstens in Fundstellen oder im Zeilentext enthalten sind:

1. Wechselkurse mit eindeutigem Währungspaar und eindeutiger Richtung für eine belegte Umrechnung (V10-40).
2. Gegenpartei und Verwendungszweck als getrennte, strukturierte Ereignisfelder (V10-52).
3. Eine belastbare Übersicht, welche weiteren Belegtypen bereits ausführbar sind und welche einzeln für V10 aktiviert werden könnten (V10-31).

Der Parser extrahiert und belegt Angaben. Er entscheidet nicht über finanzielle Buchungswirkung, Übernahme, Dubletten, Speicherung oder Nutzeroberfläche. Diese Verantwortung liegt bei V10. Die Oberfläche bearbeitet ein anderer Agent und ist nicht Teil dieses Auftrags.

## 2. Ausgangslage und Bindung

Die V10-Prüfdokumentation nennt `portman-parsers` 0.7.0, `API_VERSION` 0.6 und Ergebnisschema 1.6.0. Der bisher geprüfte Parserstand hat 35 ausführbare und 7 reine Metadaten-Handler; „ausführbar“ bedeutet nicht, dass jedes Layout eines Dokumenttyps abgedeckt ist. Maßgeblicher Stand und Handlerübersicht sind in V10 unter `docs/Parserpruefung.md` festgehalten. Vor Beginn ist der im Parserrepository tatsächlich aktuelle Branch-/Commitstand festzustellen und mit dieser Bindung abzugleichen.

Felder und Handler sind additiv und rückwärtsverträglich zu erweitern, soweit das mit dem bestehenden Vertrag vereinbar ist. Bei einer Änderung des öffentlichen DTO- oder Serialisierungsvertrags müssen API- und Schema-Version nach der dort geltenden Versionsregel angepasst werden. Eine reine Paketversionsänderung ersetzt diese Prüfung nicht. Keine stabile 0.7.0-API oder bestehende Feldbedeutung stillschweigend umdeuten.

## 3. Arbeitsphase A: Bestandsaufnahme und Formatvorschlag

Vor Implementierung ist eine knappe, reproduzierbare Matrix zu erstellen. Sie soll mindestens enthalten:

- Handler-ID, Plugin/Bank bzw. Quelle, Dokumenttyp und erkannte Layoutvariante;
- Ausführbarkeit im aktuellen Stand und tatsächlich erzeugter DTO-/Ereignistyp;
- vorhandene Felder für Betrag, Währung, Datum, Gebühren/Steuern, Instrument/Menge, Wechselkurs und Ereignisfundstellen;
- ob Gegenpartei und Verwendungszweck nur im Text/Fundstellenbereich oder bereits strukturiert vorkommen;
- vorhandene Fixtures und Tests, abgedeckte Varianten sowie bekannte Lücken;
- Status-/Confidence-Verhalten, insbesondere wann ein Parser Ergebnis, Teilresultat, Warnung oder Fehler liefert;
- Empfehlung, welche konkrete Formatvariante als nächster V10-31-Kandidat geeignet ist und welche synthetischen bzw. datenschutzgerecht bereinigten Nachweise dafür fehlen.

Die Matrix muss zwischen „Handler ausführbar“ und „Formatqualität für Übernahme ausreichend geprüft“ unterscheiden. Sie darf keine automatische Freigabe für alle Handler oder alle Dokumente eines Instituts nahelegen. Vorhandene V10-Allowlist und Importregeln bleiben außerhalb dieses Auftrags unverändert.

**Haltepunkt:** Nach Vorlage der Matrix werden konkrete zusätzliche Dokumenttypen/Layoutvarianten einzeln ausgewählt. Ohne diese Auswahl keine breite Freischaltung, keine pauschale Aktivierung von Handlergruppen und keine Vermutung, dass ein vorhandener Handler schon produktionsreif ist. Die Arbeit an den beiden strukturierten Datenverträgen aus Abschnitt 4 kann unabhängig davon fortgesetzt werden.

## 4. Vertragserweiterungen

### 4.1 Wechselkurs mit Semantik und Beleg (V10-40)

Ergänze im vorhandenen Ereignis-/DTO-Modell eine optionale, strukturierte Wechselkursangabe. Nutze die bestehende Modellkonvention; der folgende Feldsatz beschreibt die erforderliche Bedeutung und schreibt keine Klassennamen vor:

- positiver Kurs als exakter `Decimal`-Wert, niemals `float`;
- Basis- und Kurswährung als getrennte, validierte Währungscodes;
- eine verbindliche Richtungskonvention, zum Beispiel: „1 Einheit Basiswährung entspricht `rate` Einheiten Kurswährung“;
- falls der Beleg mehrere Wechselkurse oder Kursarten enthält: eindeutige Zuordnung zum jeweiligen Ereignis und Kennzeichnung der Kursart, soweit sie im Beleg steht;
- Ereignis-/Umrechnungsdatum nur dann, wenn der Beleg es ausweist; keine stillschweigende Gleichsetzung von Handels-, Buchungs-, Valuta- und Kursdatum;
- maschinenlesbare Fundstelle(n), die Kurs, Währungspaar und Richtung belegen; bei getrennten Textstellen müssen alle nötigen Belege referenziert werden.

Der Parser darf die Richtung oder ein fehlendes Währungspaar nicht aus „Preiswährung“, „Settlement-Währung“, Betragshöhe, üblichen Bankkonventionen oder einer rechnerisch passenden Division erraten. Sind beide Währungen bzw. die Richtung nicht explizit aus Beleg oder eindeutig benannter Parserstruktur ableitbar, bleiben die betreffenden Felder unbekannt und der Parser darf keinen scheinbar vollständigen Kurs erzeugen. Ein vorhandener ungerichteter Dezimalwert darf nicht als gerichteter Wechselkurs ausgegeben werden.

Validierung: positiver endlicher Dezimalwert; beide Währungen vorhanden und verschieden; Richtung nach dokumentierter Konvention eindeutig; Fundstellen vorhanden. Ungültige/mehrdeutige Angaben werden als fehlend bzw. als nachvollziehbarer Parserhinweis ausgegeben, nicht repariert. Keine EZB-Abfrage, kein Cache und keine 2-%-Vergleichslogik im Parser; das gehört zu V10-40/V10-34.

### 4.2 Gegenpartei und Verwendungszweck (V10-52)

Ergänze optionale, getrennte strukturierte Angaben am passenden einzelnen Buchungsereignis:

- `counterparty` (Gegenpartei);
- `purpose` (Verwendungszweck / Zahlungsreferenz im Sinne des Belegs; bei Bedarf die konkrete Belegterminologie dokumentieren);
- maschinenlesbare Fundstellen je Feld;
- unveränderter Rohwert des erkannten Textes; optionale Normalisierung darf den Rohwert nicht ersetzen und muss als solche gekennzeichnet sein.

Beide Felder müssen unabhängig voneinander fehlen können. Eine Gegenpartei darf nicht aus IBAN/BIC oder Bankname konstruiert werden; ein Verwendungszweck darf nicht aus Buchungstyp, Wertpapiername, Beschreibung, Referenznummer oder allgemeinem Dokumenttext abgeleitet werden. Keine Werte zwischen Buchungen desselben Dokuments übertragen. Insbesondere bei Kontoauszügen/Finanzreports muss der Parser die Zeilenfundstelle der einzelnen Bewegung nutzen; Kopf-/Fußtext oder die Fundstelle einer Nachbarzeile darf nicht als Buchungsfeld ausgegeben werden.

Erhalte `original_text`, Beschreibung, Referenzen und bestehende Fundstellen mit ihrer bisherigen Bedeutung. Die neuen Felder sind Ergänzungen, kein Ersatz für den Zeilentext. Keine sprachliche „Bereinigung“, die Ziffern, Sonderzeichen, Umlaute, Referenzen oder unterscheidende Bestandteile verliert. Wenn die Extraktion uneindeutig ist, Feld leer lassen und gegebenenfalls einen konkreten Hinweis mit Belegstelle ausgeben.

### 4.3 Allgemeine DTO- und Serienregeln

- Optionale Werte bleiben optional; „nicht im Beleg“ und „Parser konnte nicht sicher erkennen“ dürfen nicht in erfundene Werte oder Nullbeträge umgewandelt werden.
- JSON-/DTO-Roundtrip muss neue Werte einschließlich Dezimalpräzision und Fundstellen erhalten.
- Bestehende DTOs, Handler-IDs, Statuswerte und Ausgabe für unveränderte Dokumente regressionsstabil halten.
- Keine Parserabhängigkeit auf V10, GUI, PDF Lab, SQLite, HTTP oder Marktdatenanbieter hinzufügen.
- Keine V10-Fachregeln implementieren: keine Freigabeentscheidungen, Kontozuordnung, Import-/Rücknahmelogik, Dublettenerkennung oder finanzielle Aggregation.

## 5. Arbeitsphase B: einzeln ausgewählte V10-31-Formate

Nach Auswahl eines konkreten Kandidaten:

1. Dokumenttyp, Layoutvariante, erwartete Ereignisse und bekannte Abgrenzungen im Parser dokumentieren.
2. Den bestehenden Handler und die vorhandenen generischen Extraktoren verwenden. Keine bank-/layoutspezifischen Fallback-Ketten ohne belegte Notwendigkeit.
3. Nur die ausgewählte Variante implementieren und im Registry-/Capability-Vertrag gezielt aufführen.
4. Bei nicht unterstützten oder mehrdeutigen Layouts einen klaren Status/Hinweis liefern; nicht mit Teilwerten ein vollständiges Ereignis vortäuschen.
5. Für jeden neuen unterstützten Ereignistyp Feldherkunft und Bedeutung dokumentieren, einschließlich Geldbewegung gegenüber Gebühren-/Steuerdetails, damit V10 keine Details als zusätzliche Bestandsbewegung missversteht.

Eine Formatfreigabe ist jeweils auf die nachgewiesene Layoutvariante beschränkt. Andere Dateien derselben Bank oder desselben Dokumenttitels gelten dadurch nicht automatisch als unterstützt.

## 6. Datenschutz und Testdaten

- Keine echten Kontoauszüge, echten Portfolio-/Kontodaten, Zugangsdaten oder personenbezogenen Dokumente ins Repository übernehmen.
- Tests mit synthetischen Fixtures oder nachweislich datenschutzgerecht bereinigten Beispielen erstellen. Bereinigung muss auch PDF-Metadaten, eingebettete Texte, Annotationen und Dateinamen umfassen.
- Synthetische Fälle müssen die für Extraktion relevanten Layoutmerkmale realistisch abdecken; ihre Herkunft als synthetisch dokumentieren.
- Keine Test-/Debug-Ausgabe mit echten Belegdaten in Reports oder Logs.

## 7. Erforderliche Tests

Für Wechselkurs und strukturierte Buchungsfelder:

- korrekte DTO- und JSON-Serialisierung/Deserialisierung;
- exakte Dezimalpräzision, Währungspaar und Richtung anhand expliziter Belege;
- Felder bleiben unbekannt, wenn Kursrichtung, Währung oder Textquelle fehlt/mehrdeutig ist;
- getrennte Gegenpartei-/Verwendungszweckfundstellen und Zeilenisolation bei mehreren Buchungen im selben Dokument;
- keine Übernahme aus Kopfzeile, Fußzeile, Nachbarbuchung oder bloßem Gesamttext;
- Sonderzeichen, Umlaute, lange Werte, leere Werte und mehrfach vorkommende Textfragmente;
- regressionsfeste Ausgabe für bestehende Fixtures und Handler;
- ungültige Währungscodes, Null-/Negativkurse und inkonsistente Fundstellen werden kontrolliert behandelt.

Für jeden ausgewählten V10-31-Kandidaten zusätzlich:

- mindestens ein positiver synthetischer Fixture-Fall pro freizugebender Layoutvariante;
- negative bzw. mehrdeutige Layoutfälle mit erwartetem Status/Hinweis;
- Tests für exakte Beträge, Währungen, Mengen, Gebühren/Steuern und Ereigniszuordnung, soweit im Dokument vorhanden;
- Nachweis, dass nicht unterstützte Layouts nicht stillschweigend falsch klassifiziert werden.

Tests sollen Parserverhalten prüfen, nicht lediglich interne Implementierungsdetails nachschreiben.

## 8. Abnahmekriterien und Lieferumfang

Der Auftrag ist abnahmefähig, wenn das Parserteam liefert:

1. die Bestandsmatrix aus Phase A und konkrete, einzeln begrenzte Formatempfehlungen;
2. DTO-/API-/Schemaänderungen für Wechselkurs, Gegenpartei und Verwendungszweck mit dokumentierter Semantik und Fundstellenverknüpfung;
3. die nach Nutzerentscheidung ausgewählten Formatvarianten (oder eine klare Liste, dass noch keine Formatvariante implementiert wurde);
4. synthetische Fixtures und die beschriebenen positiven, negativen und Regressionstests;
5. aktualisierte Parserdokumentation mit Handler-/Formatmatrix, Grenzen und Versionsbindung;
6. erfolgreiche vollständige relevante Parsersuite, Lint/Typ-/Vertragsprüfungen gemäß Parserrepository und erfolgreicher Wheel-Build samt sauberer Installation/Importprüfung;
7. eine kurze Übergabe mit Branch/Commit, Paket/API/Schema-Version, ausgeführten Befehlen und Testergebnissen sowie offenen Fällen.

V10-seitige Integration, Speicherung, Suchfilter, Anzeige in `TransactionSummary`, EZB-Gegenprüfung und Importfreigabe sind ausdrücklich nicht Teil des Parserlieferumfangs. Sie benötigen nach Übergabe eigene Änderungen und Prüfungen im V10-Paket. V10-44 (Auswahl externer Kursanbieter) ist ebenfalls nicht Teil dieses Auftrags.

## 9. Arbeitsreihenfolge

1. Parserrepository und aktuellen Commitstand prüfen.
2. Phase-A-Matrix erstellen und Kandidaten benennen.
3. Vertrag für Wechselkurs sowie Gegenpartei/Verwendungszweck implementieren, sofern die bestehende Parserarchitektur die Belegstellen korrekt anbinden kann.
4. Tests, Versionsentscheidung und Dokumentation ergänzen.
5. Konkrete V10-31-Formate erst nach einzelnem Auswahlentscheid implementieren.
6. Ergebnis mit Commitbindung an V10 übergeben; die V10-Seite plant anschließend separat die Integration.
