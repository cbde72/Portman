# Parserauftrag: strukturierte Belegdaten und gezielte Format-Erweiterung

**Zielrepository:** `portman-parsers`
**Auftraggeber-Kontext:** Portman V10
**Bezug:** V10-24, V10-31, V10-40, V10-52, V10-74, V10-76, V10-81, V10-82, V10-83 und V10-85
**Status:** Arbeitsauftrag zur Übergabe; konkrete zusätzliche Dokumenttypen werden nach Sichtung der Bestandsaufnahme einzeln ausgewählt.

## 1. Ziel

Erweitere den Parservertrag so, dass V10 Informationen verwenden kann, die bisher höchstens in Fundstellen oder im Zeilentext enthalten sind:

1. Wechselkurse mit eindeutigem Währungspaar und eindeutiger Richtung für eine belegte Umrechnung (V10-40).
2. Gegenpartei und Verwendungszweck als getrennte, strukturierte Ereignisfelder (V10-52).
3. Eine belastbare Übersicht, welche weiteren Belegtypen bereits ausführbar sind und welche einzeln für V10 aktiviert werden könnten (V10-31).
4. Steuerjahr und fachliches Datum für belegte Freistellungsauftrags-Verbräuche (V10-24).
5. Comdirect-Dividendenstorno als eigenes Stornoereignis mit belegten Zuordnungsmerkmalen zur Originalgutschrift (V10-74).
6. Belegtes Datum der Comdirect-Einlösung aus der Gutschriftszeile (V10-76).
7. Comdirect-Finanzreport: Buchungen mit Betrag am Ende einer Textzeile nicht mit der Folgebuchung verschmelzen (V10-81).
8. Comdirect-Finanzreport: Wertpapierangaben und Buchungsreferenz aus Buchungszeilen strukturiert ausgeben (V10-83).
9. Parsermeldungen im Finanzreport nur dem belegten Ereignis bzw. Kontobereich zuordnen und Depot-Snapshotdaten samt Fundstellen nachvollziehbar ausgeben (Parseranteile V10-82 und V10-85).
10. Comdirect-Finanzreport: Kaufwert und Gewinn/Verlust je Depotposition belegt ausgeben (V10-86).
11. Comdirect-Finanzreport Layout 2017: Depotpositionen und Depotwert der Kontoübersicht erkennen; nicht erkannten Depotbestand melden statt still verwerfen (V10-94).
12. Comdirect-Dividendenstorno: belegte Kontobelastung als tatsächliche Geldbewegung (`ACTUAL`) ausgeben, statt sie wegen der fehlenden Verknüpfung zur Originalgutschrift auf `EXPECTED` zu setzen (Folge zu V10-74, siehe 4.12).
13. Dublettenwarnung `POSSIBLE_DUPLICATE` nur bei gleicher Signatur einschließlich Bankreferenz und Buchungstext; unterschiedliche belegte Referenz oder unterschiedlicher Buchungstext ist keine Dublette (V10-97, siehe 4.13).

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

**Befund am aktuell installierten lokalen V10-Pin 0.8.5 (API 0.7, Schema 1.7.0):** Der öffentliche Vertrag enthält bereits `ExchangeRate` mit positiver `Decimal`-Rate, `base_currency`, `quote_currency`, der Konvention „1 Einheit Basiswährung entspricht `rate` Einheiten Kurswährung“, optionalem Kursdatum/-typ sowie Belegreferenzen. Der Parser-Handler `bank_of_scotland.kontoauszug` erzeugt solche DTOs aus expliziten Wechselkursangaben. Dieser Handler ist nicht in V10s aktuelle Allowlist aufgenommen. Der für V10 freigegebene Comdirect-Wertpapierhandler liefert dagegen nur `SecurityTrade.exchange_rate` neben Preis- und Settlementwährung und erzeugt derzeit kein strukturiertes `ExchangeRate`. Gegenprüfung mit `default_registry()`/`registry.parse` im lokalen Wheel 0.8.5: synthetischer comdirect-Kauf wurde als `user.comdirect-ertraege/wertpapierkauf` erkannt, `events.exchange_rates` blieb leer und `SecurityTrade.exchange_rate` war `NOT_FOUND`; der Reproduktionsfall ist in `docs/Parserpruefung.md` protokolliert. Daher soll der Parserauftrag die bestehende DTO-Struktur im ausgewählten Comdirect-Handler befüllen, nicht eine zweite Kursstruktur einführen oder Bank of Scotland implizit für V10 freigeben.

Der Comdirect-Handler darf `ExchangeRate` nur ausgeben, wenn die erforderlichen Werte und ihre Belegstellen ausdrücklich aus dem Dokument hervorgehen. Nutze die bestehende Modellkonvention; der folgende Feldsatz beschreibt die erforderliche Bedeutung:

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

### 4.4 Steuerjahr und Freistellungsauftrags-Verbrauch (V10-24)

Für steuerliche Belege, die einen tatsächlich verwendeten Freistellungsauftrag ausweisen, muss V10 den belegten Verbrauch nur dem passenden Steuerjahr und Steuerbezug zuordnen können. Der Parser soll deshalb die vorhandene Steuerfakt-Struktur und deren Quellen ergänzen, soweit der Beleg diese Angaben eindeutig enthält:

**Befund am aktuell installierten lokalen V10-Pin 0.8.5 (API 0.7, Schema 1.7.0):** `TaxEvent` enthält bereits `tax_year`, `accrual_date`, `tax_event_id`, `exemption_order_used` und `evidence_ids`. Der aktuelle Comdirect-Handler füllt Jahr und steuerliches Datum aus dem erkannten Zuflussdatum; ohne dieses Datum bleiben beide leer. Bei Steuerereignissen verweist `evidence_ids` jedoch auf den allgemeinen Belegtyp-Auszug (`field="document_type"`), nicht auf je ein Fundstellenobjekt für Steuerjahr, Zuflussdatum und Freistellungsauftragsverbrauch. Der Parserauftrag verlangt daher keine erneute Einführung der vorhandenen DTO-Felder, sondern die fachliche Absicherung der Extraktion und eine feldgenaue Belegzuordnung. Dieser Befund stammt aus dem installierten Wheel; Parsercode wurde in V10 nicht geändert.

- Steuerjahr als eigene Ganzzahl, wenn es ausdrücklich im Beleg steht oder aus einem eindeutig belegten steuerlichen Zuflussdatum ableitbar ist; ein bloßes Dokument-/Buchungsdatum reicht nicht.
- Steuerlicher Zufluss-/Wirksamkeitstag getrennt von Dokument-, Buchungs-, Handels- und Valutadatum; nur ausgeben, wenn der Beleg die steuerliche Bedeutung explizit trägt.
- `exemption_order_used` nur für einen ausdrücklich ausgewiesenen Verbrauch, nicht für den beantragten Gesamtauftrag, ein verfügbares Restbudget oder einen kumulierten Jahresstand.
- Feldfundstellen für Steuerjahr, steuerliches Datum und Verbrauchsbetrag. Bei mehreren Zeilen/Vorgängen muss jeder Wert dem richtigen Ereignis zugeordnet bleiben.
- Falls die Parserstruktur `tax_event_id` oder entsprechende Referenzkennungen liefert, stabile, vorgangsbezogene Kennzeichnung beibehalten; nicht mehrere Verbrauchsvorgänge anhand des gleichen Betrags oder Textes verschmelzen.

Kein Steuerjahr, Steuerdatum, Steuerbezug oder Verbrauch darf aus dem aktuellen Kalenderjahr, dem Dateinamen, dem Dokumentdatum, der Kontoinhaberschaft oder einem Gesamt-/Restbetrag erraten werden. Wenn das Jahr oder die Steuerzeile mehrdeutig ist, bleibt das betreffende Feld unbekannt. Die V10-Anwendung ordnet den erkannten Kontenbezug einem lokal gepflegten Steuerbezug zu und speichert den Verbrauch erst nach ausdrücklicher Bestätigung; der Parser erzeugt keine Geldbewegung und wählt keinen Steuerpflichtigen.

Zusätzliche Parserprüfungen: explizites Steuerjahr mit und ohne steuerliches Datum; Jahr nur aus belegtem Zuflussdatum; Dokumentdatum ohne Steuerjahr darf kein Jahr erzeugen; mehrere Steuerjahre/Zeilen im selben Beleg bleiben getrennt; kumulierter Verbrauch wird nicht als Einzelverbrauch ausgegeben; fehlende oder mehrdeutige Steuerangaben bleiben unbekannt; JSON-Roundtrip erhält Jahr, Datum, Vorgangskennung und jeweilige Fundstellen.

### 4.5 Dividendenstorno (V10-74)

**Befund am lokalen Parserstand (9. November 2026, nur gelesen):** Der öffentliche Vertrag kennt bereits `EventKind.REVERSAL` und am Ereignis `reversal_of_event_id`; Gebührenstornos sind über `FeeEffect.REVERSAL` mit `reverses_fee_id` abgebildet. Kein Plugin – auch nicht der für V10 freigegebene Comdirect-Ertragshandler – erkennt bisher einen Dividendenstorno; ein solcher Beleg wird nicht als Storno ausgegeben. V10 markiert Ereignisse der Art `REVERSAL` heute als „Storno-/Korrekturbezug fachlich nicht unterstützt“.

Der Comdirect-Ertragshandler soll einen Dividenden-/Ertragsstorno als eigenes Ereignis `REVERSAL` ausgeben, nur wenn der Beleg ihn ausdrücklich als Storno bzw. Stornierung einer Ertragsgutschrift ausweist. Da Originalgutschrift und Storno in getrennten Dokumenten stehen, kann `reversal_of_event_id` dokumentübergreifend nicht gesetzt werden; stattdessen liefert der Parser die belegten Zuordnungsmerkmale, jeweils mit Feldfundstelle:

- Instrument (ISIN und/oder WKN) und Instrumentname wie im Beleg;
- Bezugsdaten der stornierten Gutschrift (Ex-Tag, Zahltag, Geschäfts-/Valutadatum), jeweils nur mit belegter Bedeutung, keine Gleichsetzung der Datumsarten;
- Stückzahl/Nominale als Zuordnungsangabe; der Parser erzeugt daraus keine Depotbewegung;
- Storno-Belegbetrag mit Währung und Vorzeichen bzw. Richtung wie im Beleg, getrennt von gegebenenfalls ausgewiesenen Steuer-/Gebührenkorrekturen;
- Referenz-, Abrechnungs- oder Ordnernummer der Originalgutschrift nur, wenn der Beleg sie ausdrücklich der stornierten Abrechnung zuordnet; eine Referenz des Stornobelegs selbst darf nicht als Referenz der Originalgutschrift ausgegeben werden;
- Konto-/Depotkennung wie bei den übrigen Comdirect-Ertragsbelegen.

Eine im Beleg genannte Neuabrechnung ist ein eigenes Ereignis bzw. ein eigener Beleg und wird nicht mit dem Storno verrechnet. Keine Zuordnung zur Originalgutschrift, keine Suche nach der Kontobelastung und keine Betragsabgleiche im Parser; das übernimmt V10 (V10-74). Fehlen Instrument oder Bezugsdatum oder sind sie mehrdeutig, bleibt das Feld leer und der Parser gibt einen Hinweis mit Belegstelle aus, statt ein vollständiges Stornoereignis vorzutäuschen.

Zusätzliche Parserprüfungen (synthetische Fixtures, keine echten Belege): Dividendenstorno wird als `REVERSAL` mit allen belegten Merkmalen und Fundstellen erkannt; eine normale Dividendengutschrift bleibt unverändert (Regression); Storno ohne Originalreferenz liefert die übrigen Merkmale ohne erfundene Referenz; Stornobeleg mit genannter Neuabrechnung erzeugt keine verrechnete Nettobewegung; Steuerkorrekturen bleiben getrennt vom Belegbetrag; JSON-Roundtrip erhält Art, Beträge, Daten, Stückzahl und Fundstellen. API-/Schemaversion nach Versionsregel prüfen, falls neue Felder nötig sind.

### 4.6 Datum der Comdirect-Einlösung (V10-76)

**Befund (9. November 2026, Profilkopie, nur gelesen):** Ein Comdirect-Einlösungsbeleg (Handler `einloesung`, ETF-Einlösung mit Gutschrift und negativer Stückbewegung) liefert `event_date`, `trade_date`, `execution_date` und `value_date` jeweils mit `unknown_reason="not_found"`; auch die Geldbewegung hat kein Datum. Der Beleg weist das Datum in der Gutschriftszeile „Zu Ihren Gunsten vor Steuern“ zwischen Konto und Betrag aus, jedoch ohne die Beschriftung „Valuta“ bzw. „zahlbar ab“, die das Muster `VALUTA` verlangt. V10 kann den Vorgang daher nicht übernehmen.

Der Handler soll dieses Datum nur dann ausgeben, wenn seine Bedeutung aus dem Layout belegt ist (z. B. Spaltenkopf der Gutschriftszeile wie Valuta/Buchungstag), und zwar als die belegte Datumsart samt Fundstelle; zusätzlich das Datum der zugehörigen Geldbewegung. Kein Datum aus Dokument-/Druckdatum, Dateiname oder benachbarten Zeilen ableiten; ist die Bedeutung nicht eindeutig, bleibt das Feld unbekannt und der Parser gibt einen Hinweis mit Belegstelle aus.

Zusätzliche Parserprüfungen (synthetische Fixtures, keine echten Belege): Einlösung mit Datum in der Gutschriftszeile liefert belegte Datumsart, Bewegungsdatum und Fundstelle; vorhandene Layouts mit „Valuta“/„zahlbar ab“ bleiben unverändert (Regression); Gutschriftszeile ohne erkennbare Datumsbedeutung erzeugt kein geratenes Datum; JSON-Roundtrip erhält Datum und Fundstelle. Gleiches Muster für Kauf/Verkauf/Dividende prüfen und Befund dokumentieren.

### 4.7 Finanzreport: verschmolzene Buchungen (V10-81)

**Befund (9. November 2026, installiertes Paket in `.venv`, synthetisch nachgestellt, nur gelesen):** Im Plugin `comdirect.finanzreport` beginnt ein Buchungsblock mit Buchungstag- und Valutazeile; ein Betrag wird nur erkannt, wenn er allein auf einer Zeile steht (`FR_BOOKING_AMOUNT`) oder die Zeile mit dem Datum beginnt (`FR_ROW`). Im Layout 2015 steht der Betrag einer Lastschrift am Ende der letzten Verwendungszweckzeile:

```
‹Datum›
‹Datum›
Lastschrift/Belast.
<Referenz>
<Händler> EC <Terminal> <Kennung> ‹Betrag›
‹Datum›
‹Datum›
Auszahlung GAA
...
EUR ‹Betrag› GEB.EUR 0,00
‹Betrag›
```

Der erste Block bleibt ohne Betrag; Buchungstag und Valuta der Folgebuchung landen als Text in seinem Verwendungszweck, und erst `‹Betrag›` schließt ihn ab. Ergebnis: eine Buchung am ‹Datum› über ‹Betrag› mit vermischtem Text; die Lastschrift über ‹Betrag› fehlt, die Auszahlung trägt das falsche Datum. Gemeldet wird nur `BALANCE_MISMATCH` ohne Hinweis auf die betroffene Buchung.

Der Handler soll:

- in einem offenen Block ohne Betrag einen vorzeichenbehafteten Betrag am Zeilenende als Buchungsbetrag übernehmen und den Block abschließen; der Text davor bleibt Verwendungszweck. Unsignierte Beträge im Text (z. B. `EUR ‹Betrag› GEB.EUR 0,00`) bleiben Verwendungszweck;
- zwei unmittelbar aufeinanderfolgende Datumszeilen innerhalb eines Blocks, der bereits Verwendungszweck enthält, als Beginn einer neuen Buchung behandeln; der offene Block ohne Betrag wird dann als `INCOMPLETE_BOOKING` mit Belegstelle gemeldet statt verschmolzen;
- bei `BALANCE_MISMATCH` nichts nachträglich verrechnen oder ergänzen.

Zusätzliche Parserprüfungen (synthetische Fixtures, keine echten Belege): obiger Ausschnitt ergibt zwei Buchungen (‹Datum› ‹Betrag› und ‹Datum›/Valuta ‹Datum› ‹Betrag›) mit getrennten Verwendungszwecken und stimmigem Saldo; Betrag allein auf eigener Zeile und `FR_ROW`-Zeilen bleiben unverändert (Regression); unsignierter Betrag im Verwendungszweck schließt keinen Block; Block ohne jeden Betrag vor neuem Datumspaar ergibt `INCOMPLETE_BOOKING` und keine verschmolzene Buchung; Evidenz je Buchung umfasst nur die eigenen Zeilen. Historisches Layout (`FR_ROW_TYPE_FIRST`, historischer Modus) auf dieselbe Ursache prüfen und Befund dokumentieren.

### 4.8 Finanzreport: Wertpapierangaben und Buchungsreferenz (V10-83)

**Befund (9. November 2026, Nutzerbeleg Layout 2015, Vorschau gelesen):** Eine Wertpapierkauf-Belastung im Finanzreport enthält Vorgang, Buchungsreferenz, Wertpapiername, WKN und ISIN:

```
‹Datum›
‹Datum›
Wertpapiere
<Buchungsreferenz der Form 0ME…/2>
<Wertpapiername>
WPKNR: <WKN> ISIN:
<ISIN>
‹Betrag›
```

Der Parser gibt nur Betrag, Daten und Freitext aus; `security_name`, `security_wkn` und `security_isin` sind `Unbekannt`, `bank_reference` fehlt (`bank_reference_status: MISSING`). Dasselbe gilt für die übrigen Buchungen mit Referenzzeile (z. B. Gehaltsgutschrift `<Referenz>/5302`). Ohne diese Angaben kann V10 die Reportzeile nicht sicher der Kaufbuchung aus der Wertpapierabrechnung zuordnen und behandelt jede Reportzeile als referenzlos.

Der Handler soll, jeweils mit Feldfundstelle:

- bei Vorgang „Wertpapiere“ (und gleichartigen Vorgängen mit `WPKNR:`/`ISIN:`) Wertpapiername, WKN und ISIN wie im Beleg ausgeben; über Zeilen umbrochene Angaben zusammenführen; ISIN nur bei gültiger Prüfziffer;
- die Referenzzeile unter dem Vorgang als Buchungsreferenz der Bank ausgeben und ihre Bedeutung dokumentieren (Buchungs-/Transaktionsreferenz, keine Order- oder Abrechnungsnummer); Status `RECOGNIZED` nur bei eindeutigem Format, sonst `AMBIGUOUS`/`INVALID` mit Hinweis;
- keine Stückzahl, keinen Kurs und keine Depotbewegung aus der Reportzeile ableiten; die Reportzeile bleibt eine Geldbewegung.

Zusätzliche Parserprüfungen (synthetische Fixtures): Wertpapierzeile liefert Name, WKN, ISIN und Referenz mit Fundstellen; Zeile ohne ISIN liefert WKN und lässt ISIN unbekannt; ungültige ISIN wird nicht ausgegeben; Gehalts-/Lastschriftzeilen liefern nur die Referenz; Layouts ohne Referenzzeile bleiben unverändert (Regression); JSON-Roundtrip. API-/Schemaversion nach Versionsregel prüfen.

### 4.9 Finanzreport: Meldungs- und Snapshotbelege (Parseranteile V10-82 und V10-85)

V10-82 ist überwiegend ein V10-Kernauftrag zur Zuordnung und Anzeige von Dokumentmeldungen. Der Parseranteil beschränkt sich darauf, den Bezug einer Meldung nicht zu verlieren oder zu erfinden:

- Ereignisbezogene Meldungen erhalten weiterhin ihre `event_id` und die passenden `evidence_ids`; sie dürfen nicht als dokumentweite Meldung ausgegeben werden.
- Eine dokument- oder kontobereichsbezogene Meldung (z. B. `BALANCE_MISMATCH`, `INCOMPLETE_BOOKING` oder ein nicht eindeutig aufgelöster Kontobereich) bleibt ohne `event_id`, sofern kein einzelnes Ereignis belegt ist. Wenn das Parser-DTO einen Kontobezug vorsieht, darf dieser nur gesetzt werden, wenn der betroffene Kontobereich aus dem Beleg eindeutig feststeht; die Meldung braucht dann eine Fundstelle in genau diesem Bereich.
- Keine Meldung duplizieren, um sie künstlich jedem Buchungskandidaten zuzuordnen. Das einmalige Anzeigen von Dokumentmeldungen und die Entscheidung, welche Buchungen ein Kontofehler blockiert, bleiben V10-Verantwortung.

V10-85 ist ein V10-Diagnoseauftrag zum fehlenden Depotbestand aus einem Finanzreport 2015. Der Parserteil der Diagnose soll am tatsächlichen Handleroutput nachvollziehen und dokumentieren:

- ob für die synthetische, datenschutzgerechte Reproduktion ein `DEPOT_REPORT_SNAPSHOT`-Ereignis entsteht und welche `depot_position`-Fundstellen zu ihm gehören;
- ob pro Position WKN/ISIN, Name, Verwahrart, Stückzahl und Währung/Kurswert mit getrennten, passenden Quellen ausgegeben werden; unbekannte oder mehrdeutige Instrumentkennungen bleiben unbekannt und werden nicht aus Nachbarpositionen übernommen;
- ob ein USD-Kurs bzw. ein nicht verfügbarer Kurs die Positionserfassung unzulässig verhindert oder ob lediglich das optionale Preisfeld unbekannt bleibt. Der Parser darf weder Wechselkurse noch fehlende Kurse erraten.

Diese beiden Diagnosepunkte erfordern zunächst keinen neuen DTO-Vertrag. Wird bei der Prüfung eine fehlende Zuordnungs- oder Fundstellenmöglichkeit im öffentlichen Parservertrag festgestellt, den konkreten Vertragsbedarf samt Beispieldaten und Versionsauswirkung dokumentieren und vor einer inkompatiblen Änderung rückkoppeln. Instrumentzuordnung, Kandidatenblockierung, Commit, Bestandsindex und Webanzeige bleiben V10-Verantwortung.

Zusätzliche Parserprüfungen (synthetische Fixtures): Ereigniswarnung behält Ereignisbezug und Fundstelle; Kontobereichswarnung bleibt genau diesem Bereich zugeordnet, wenn dieser eindeutig belegt ist; mehrdeutiger Kontobereich erzeugt keinen geratenen Kontobezug; ein Depotreport liefert eine Snapshot-/Positionsbelegstruktur mit isolierten Quellen; WKN-only-Positionen bleiben ohne ISIN; USD-Positionen behalten ihren belegten Bestand auch bei unbekanntem Kurs. JSON-Roundtrip für Meldungsbezug, Snapshotpositionen und Fundstellen.

### 4.10 Finanzreport: Kaufwert und Gewinn/Verlust je Depotposition (V10-86)

**Befund (9. November 2026, installiertes Paket in `.venv`, nur gelesen):** Der Finanzreport weist je Position Kurswert, Stückzinsen, Kaufwert und Gewinn/Verlust aus (Beispielzeile: `<WKN> / Girosammelverwahrung <Name> ‹Betrag› 31,‹Betrag› ‹Betrag› ‹Betrag› ‹Betrag› ‹Betrag›`). Der Handler liest Kaufwert und Gewinn/Verlust bereits für die Abstimmungsprüfung `DEPOT_POSITION_MISMATCH`, das öffentliche `DepotPosition` enthält jedoch nur `security_id`, `quantity`, `security_name`, `market_value`, `currency`, `price` und `price_date`. V10 kann daher keinen Kaufwert laut Bank anzeigen.

Der Vertrag soll je Position zusätzlich, jeweils als `FieldValue` mit Fundstelle, ausgeben:

- Kaufwert laut Bank (Spalte „Kaufwert“) mit Währung; Bedeutung dokumentieren: Bankangabe, keine von V10 berechneten Anschaffungskosten, Methode der Bank unbekannt;
- Gewinn/Verlust laut Bank mit Vorzeichen;
- Stückzinsen nur, wenn belegt und von null verschieden bzw. ausdrücklich ausgewiesen;
- bestehender Kurswert unverändert; bei fehlender Spalte bleibt das jeweilige Feld unbekannt, nicht null.

Keine Neuberechnung von Kaufwert aus Kurswert minus Gewinn im Parser; die vorhandene Abstimmungsprüfung bleibt Meldung. Versionsregel beachten (neue optionale Felder, Minor-Version).

Parser 0.8.9 / Ergebnisschema 1.11.0 ergänzt explizite Währungsfelder `market_value_currency`, `purchase_value_currency`, `gain_loss_currency` und `accrued_interest_currency`. Die bisherige allgemeine `currency` bleibt aus Kompatibilitätsgründen erhalten; V10 verwendet sie nur als Fallback für ältere Parserergebnisse. Jede der vier Bankangaben erhält ein eigenes Evidenzbündel (Fundstelle, Seite, Auszug und Quellbezug), das V10 separat speichert und über `get_depot_holdings()` zurückgibt. Unbekannte Beträge oder Währungen bleiben unbekannt. Regressionen prüfen Werte, Währungen, JSON-Roundtrip und V10-Import bis zum Holding-DTO.

### 4.11 Finanzreport Layout 2017: Depotbestand wird still verworfen (V10-94)

**Befund (9. November 2026, installiertes Paket in `.venv`, Nutzerbeleg „Finanzreport Nr. 10 per ‹Datum›“, nur Zeilenformen ausgewertet):** Ergebnis 18 Geldbuchungen, 0 Depots, 0 Snapshots, keine Meldung. Zwei Ursachen:

1. Positionsbeginn: `FR_POSITION_HEAD` (`comdirect.py:706`) verlangt `<WKN> / Girosammelverwahrung|Wertpapierrechnung` als eigene Zeile. Im Layout 2017 steht nach dem Spaltenkopf (`Depotbestand EUR EUR EUR`, `Bezeichnung Anzahl/Nominal letzter`, `Kurs`, `Währung Kurswert`, `Stückzinsen`, `Kaufwert Gewinn/Verlust`) je Position:

   ```
   <WKN>
   <Wertpapiername>
   <Stück> <Kurs> <EUR|USD> <Kurswert>
   +<Stückzinsen>
   <Kaufwert> +<Gewinn/Verlust>
   ```

   Ohne Verwahrart beginnt keine Position; alle Folgezeilen werden übergangen.
2. Kontoübersicht: Die Zeile `Depot +<Betrag>` wird nicht als Depotwert erkannt (`comdirect.py:1002–1006` erwartet `Depot` allein bzw. Betrag auf der Folgezeile). Damit fehlt auch `depot_expected`; der Handler legt kein Depot an und meldet nichts.

Der Handler soll:

- das Layout 2017 als eigene, belegte Variante erkennen (Spaltenkopf wie oben, WKN-Zeile gefolgt von Name und Wertezeile); Verwahrart bleibt unbekannt; Kurswährung wie belegt, Kurswert/Kaufwert in EUR laut Spaltenkopf; Kaufwert und Gewinn/Verlust nach 4.10;
- `Depot <Betrag>` in der Kontoübersicht als Depotgesamtwert erkennen und mit `Gesamtkurswert` bzw. Positionssumme abstimmen (bestehende Prüfungen `DEPOT_TOTAL_MISMATCH`, `DEPOT_OVERVIEW_MISMATCH`);
- eine Meldung (Schwere ERROR, z. B. `DEPOT_POSITIONS_UNRECOGNIZED`) mit Fundstelle ausgeben, wenn Kontoübersicht oder Depotabschnitt einen Depotbestand ausweisen, aber keine Position erkannt wurde; nie still verwerfen;
- Depotnummer wie bisher (Depot- oder Kundennummer); Stichtag aus „per <Datum>“.

Zusätzliche Parserprüfungen (synthetische Fixtures): Layout 2017 mit EUR- und USD-Position liefert Snapshot mit beiden Positionen, Stückzahl, Kurswert und Fundstellen; Positionssumme stimmt mit `Gesamtkurswert` und `Depot <Betrag>` überein; abweichende Summe ergibt die bestehende Abstimmungsmeldung; Depotabschnitt mit unbekanntem Positionsformat ergibt `DEPOT_POSITIONS_UNRECOGNIZED` statt leerem Ergebnis; bisherige Layouts (`<WKN> / Verwahrart`, `FR_POSITION_ROW`, Layout 2015) unverändert (Regression); JSON-Roundtrip.

### 4.12 Dividendenstorno: Status der Geldbewegung (Folge zu V10-74)

**Befund am installierten Parser (`.venv`, API 0.10/Schema 1.10.0, 10. November 2026, nur gelesen):** Der Comdirect-Ertragshandler erkennt „Storno – Abrechnung Dividenden-/Ertragsgutschrift“, gibt das Ereignis als `REVERSAL` mit `reversal_details` (Originalreferenz, Bezugsdaten, Stückzahl, jeweils mit Fundstelle) aus und meldet `COMDIRECT_DIVIDEND_REVERSAL_UNLINKED`. Die Geldbewegung erhält aber `CashMovementType.REVERSAL` mit `CashStatus.EXPECTED`, auch wenn der Beleg die Belastung („Zu Ihren Lasten“, Konto, Valuta) ausdrücklich ausweist. Ursache ist die fehlende Verknüpfung zur Originalgutschrift (`cash_status=ACTUAL if account_id and not (adjustment or reversal)`).

Die fehlende Verknüpfung betrifft den Bezug, nicht die Tatsache der Kontobuchung. V10 übersteuert keinen Parserstatus und blockiert erwartete Geldbewegungen; ein belegter Storno ist deshalb heute nicht übernehmbar.

Der Handler soll:

- die Storno-Geldbewegung als `ACTUAL` ausgeben, wenn Belastungsrichtung, Betrag mit Währung, Kontokennung und Valuta bzw. Buchungstag im Beleg eindeutig belegt sind – unter denselben Regeln wie bei der normalen Dividendengutschrift;
- `EXPECTED` nur behalten, wenn eine dieser Angaben fehlt oder mehrdeutig ist, und dann den fehlenden Punkt als Meldung mit Fundstelle nennen;
- `COMDIRECT_DIVIDEND_REVERSAL_UNLINKED` als Hinweis auf die fehlende Ursprungsverknüpfung beibehalten, ohne den Geldstatus daran zu koppeln;
- Art `REVERSAL`, `reversal_details` und Fundstellen unverändert lassen; keine Suche nach der Originalgutschrift und keine Verrechnung im Parser.

Zusätzliche Parserprüfungen (synthetische Fixtures): Storno mit „Zu Ihren Lasten“, IBAN und Valuta ergibt `ACTUAL`; Storno ohne Kontokennung oder ohne Valuta bleibt `EXPECTED` mit Meldung; die Meldung `COMDIRECT_DIVIDEND_REVERSAL_UNLINKED` bleibt erhalten; normale Dividendengutschrift unverändert (Regression); JSON-Roundtrip.

**V10-Seite nach Lieferung (eigener Auftrag):** Die Vorschau zeigt den belegten Ursprungsbezug bereits an (`reversal_*`-Referenzen). Die Kernverknüpfung Storno → Ursprungsvorgang (eigene Buchung mit Gegenvorzeichen und Verweis, Auflösung über die Originalreferenz, Rücknahmeschutz) und die Aufhebung des Blockers „Storno-/Korrekturbezug fachlich nicht unterstützt“ folgen erst, wenn der Parser buchbare Stornos liefert.

### 4.13 Dublettenwarnung: Referenz und Buchungstext berücksichtigen (V10-97)

**Befund am installierten Parser (`.venv`, API 0.10/Schema 1.10.0, 10. November 2026, nur gelesen):** `validate_parsed_document` meldet `POSSIBLE_DUPLICATE` (Schwere `WARNING`, am zweiten Ereignis), wenn zwei Ereignisse **desselben Dokuments** dieselbe Signatur haben (`validation/references.py`, `possible_duplicate_events`): Ereignisart, Ereignisdatum, Geldbewegungen (Betrag, Währung, `account_ref`) und Wertpapier/Stückzahl. Bankreferenz, Verwendungszweck und Gegenpartei gehen nicht ein. Zwei echte, gleich hohe Buchungen am selben Tag (z. B. zwei Sparplan-Lastschriften oder zwei Kartenzahlungen im Finanzreport) werden dadurch als mögliche Dublette gemeldet. V10 setzt jeden Kandidaten mit Parserwarnung auf `needs_review`.

**Nutzerentscheidung (10. November 2026):** Sind Buchungstag und Betrag gleich, aber Vorgangsreferenz oder Buchungstext verschieden, handelt es sich nicht um eine Dublette.

Die Prüfung soll:

- die bestehende Signatur beibehalten und zusätzlich vergleichen: `bank_reference` sowie den Buchungstext, bestehend aus `purpose` und `counterparty`;
- **keine** Warnung ausgeben, wenn beide Ereignisse eine belegte Bankreferenz mit Status `RECOGNIZED` haben und diese verschieden sind;
- **keine** Warnung ausgeben, wenn beide Ereignisse einen belegten Buchungstext haben und dieser nach Normalisierung verschieden ist. Normalisierung: Unicode NFKC, Leerraum zu einem Leerzeichen zusammenfassen, Ränder entfernen, `casefold`; kein Teiltext- oder Ähnlichkeitsvergleich;
- die Warnung **beibehalten**, wenn Referenz und Buchungstext gleich sind oder wenn eine der Angaben auf einer Seite fehlt bzw. unbekannt ist. Fehlend ist unbekannt, nicht verschieden;
- die Meldung so ergänzen, dass sie die verglichenen Merkmale nennt (z. B. „gleiche Signatur, gleiche Referenz“ bzw. „gleiche Signatur, Referenz/Text unbekannt“).

Voraussetzung: Die Handler liefern Referenz und Buchungstext je Zeile strukturiert (Finanzreport: 4.2 und 4.8). Kein Rückgriff auf Freitext außerhalb dieser Felder.

Zusätzliche Parserprüfungen (synthetische Fixtures): zwei Finanzreportzeilen mit gleichem Tag und Betrag, aber verschiedener Referenz → keine Warnung; gleiche Referenz fehlt beidseitig, verschiedener Verwendungszweck → keine Warnung; Texte unterscheiden sich nur in Groß-/Kleinschreibung oder Leerraum → Warnung bleibt; Referenz auf einer Seite unbekannt und Text gleich → Warnung bleibt; vollständig gleiche Zeilen → Warnung bleibt (Regression); JSON-Roundtrip der Meldung.

## 5. Arbeitsphase B: einzeln ausgewählte V10-31-Formate

Nach Auswahl eines konkreten Kandidaten:

1. Dokumenttyp, Layoutvariante, erwartete Ereignisse und bekannte Abgrenzungen im Parser dokumentieren.
2. Den bestehenden Handler und die vorhandenen generischen Extraktoren verwenden. Keine bank-/layoutspezifischen Fallback-Ketten ohne belegte Notwendigkeit.
3. Nur die ausgewählte Variante implementieren und im Registry-/Capability-Vertrag gezielt aufführen.
4. Bei nicht unterstützten oder mehrdeutigen Layouts einen klaren Status/Hinweis liefern; nicht mit Teilwerten ein vollständiges Ereignis vortäuschen.
5. Für jeden neuen unterstützten Ereignistyp Feldherkunft und Bedeutung dokumentieren, einschließlich Geldbewegung gegenüber Gebühren-/Steuerdetails, damit V10 keine Details als zusätzliche Bestandsbewegung missversteht.

Eine Formatfreigabe ist jeweils auf die nachgewiesene Layoutvariante beschränkt. Andere Dateien derselben Bank oder desselben Dokumenttitels gelten dadurch nicht automatisch als unterstützt.

### 5.1 Folgeauftrag nach Abschluss der offenen V10-Kernaufgaben: ING, Baader, Deka und FNZ

Der Nutzer hat zusätzlich beauftragt, nach Abschluss der offenen V10-Kernaufgaben die Parserhandler für ING, Baader, Deka und FNZ/finvesto zu vervollständigen. Das ist ein nachgelagerter Parserauftrag; es ändert weder die aktuelle V10-Allowlist noch die bereits beschränkte V10-31-Freigabe für Baader-Wertpapierabrechnungen als BUY/SELL-Zweitbeleg.

Erster Liefergegenstand dieses Folgeauftrags ist eine aktualisierte, reproduzierbare Bestandsmatrix aus dem tatsächlich gebundenen Parser-Wheel. Sie muss je gewünschter Quelle `plugin_id`, `handler_id`, ausführbaren Ereignistyp, erkannte Layoutvarianten, vorhandene synthetische Fixtures/Tests, aktuelle Datenfelder, V10-Nutzbarkeit und konkrete Lücken ausweisen. Bereits ausführbare Parserhandler sind nicht automatisch V10-freigegeben und werden nicht dupliziert. Besonders bei Baader bleibt das erwartete Settlement von einer tatsächlichen Kontobuchung getrennt.

Die Matrix muss für ING, Baader, Deka und FNZ konkrete Kandidaten mit positiven und negativen Layoutnachweisen benennen. Danach werden Dokumenttyp und Layoutvariante jeweils einzeln zur Umsetzung ausgewählt; bis zu dieser Einzelentscheidung keine pauschale Implementierung, Handlergruppenfreigabe oder V10-Allowlist-Erweiterung. Falls eine Layoutvariante einen neuen DTO-Vertrag benötigt, gelten zusätzlich die Versions-, Quellenbeleg-, Rundtrip- und Regressionserfordernisse dieses Auftrags.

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
