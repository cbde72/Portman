# Parserauftrag: strukturierte Belegdaten und gezielte Format-Erweiterung

**Zielrepository:** `portman-parsers`
**Auftraggeber-Kontext:** Portman V10
**Bezug:** V10-24, V10-31, V10-40, V10-52, V10-74, V10-76, V10-81, V10-82, V10-83 und V10-85
**Status:** Arbeitsauftrag zur Übergabe; konkrete zusätzliche Dokumenttypen werden nach Sichtung der Bestandsaufnahme einzeln ausgewählt.

## Aktuelle Aufgabenlage (10. November 2026)

Die folgenden Vertragserweiterungen und konkreten Comdirect-Aufgaben sind laut Parserrepository bereits umgesetzt und geprüft: 4.1–4.7, 4.9–4.12 sowie 4.13 (Dublettenabgleich nach belegter Bankreferenz und Buchungstext). Sie bleiben unten als fachliche Abnahmespezifikation und Verlauf erhalten; sie sind keine offenen Implementierungsaufträge.

**Vorrang (Nutzerentscheidung 10. November 2026): 4.17 Punkt 1 (kein Gesamtabbruch, u. a. doppelte Visa-Konten in Parser 0.9.1) zuerst, danach 4.17 insgesamt; 4.14–4.16 bauen darauf auf.** **Nächster Parserauftrag: 4.14 und 4.15 zusammen (Comdirect-Finanzreport).** Beide betreffen dieselbe Zeilenerkennung; 4.15 liefert die Referenz, die 4.14 für den Dublettenvergleich braucht. Übergabe:

- **Ausgangsstand:** V10 pinnt Parser-Wheel 0.8.11 (V10-Commit `2ce96a2`). Befunde stammen aus Nutzerbelegen im Web-Testprofil; nur synthetische Fixtures verwenden, keine echten Belege, Referenzen, IBANs oder Kartennummern übernehmen.
- **Reihenfolge:** (1) 4.15 Referenzzeile in allen Layouts (einzeilig bis etwa 2018, zweizeilig ab etwa 2019) als `bank_reference` mit Fundstelle; Wertpapiername ohne Referenz. (2) 4.14 Vorgang, Buchungstext und Gegenpartei für „Übertrag / Überweisung“ und „Entgelte“ strukturiert ausgeben; Dublettensignatur mit `account_id` (ersatzweise `account_ref`), `movement_type` und belegter Valuta. (3) 4.15 Abschnitt „Visa-Karte <Nummer>“ als eigenes Konto der Art Kreditkarte mit Salden, Buchungen, Fremdwährungsbetrag und `ExchangeRate` nach 4.1. (4) 4.15 nicht erkannte Konto-/Kartenabschnitte der Kontoübersicht als ERROR-Meldung mit Fundstelle statt still verwerfen.
- **Nicht im Umfang:** Andere Banken und Dokumenttypen (5.1), Kurswährung im Depotbestand, Änderungen an V10.
- **Abnahme:** Die in 4.14 und 4.15 genannten synthetischen Tests (Layouts 2016/2019/2022, zwei Konten am selben Tag, verschiedene Buchungsart, verschiedene Referenz, vollständig gleiche Zeilen weiter als Warnung, Kreditkarte mit EUR/USD, unbekannter Abschnitt) plus Regression bisheriger Layouts und JSON-Roundtrip; vollständige Parsersuite, Lint und Wheel-Build. Versions-/Schemaänderung dokumentieren.
- **Übergabe an V10:** Branch/Commit, Paket-/API-/Schemaversion, ausgeführte Befehle und Ergebnisse, offene Fälle. V10 aktualisiert danach den Pin und prüft die Dublettenwarnungen im Web-Testprofil. Die Kreditkartenbuchungen übernimmt V10 erst nach der Entscheidung zu V10-104; wie V10 einen gelieferten Kreditkartenabschnitt bis dahin behandelt, klärt V10-104.

**Stand 4.14 vor Umsetzung:** Abschnitt 4.14 ist nicht umgesetzt. Im aktuellen `possible_duplicate_event_details` wird die Dublettensignatur weiterhin aus `event.kind`, `event.event_date`, Geldbewegung `(amount, currency, account_ref)` und Wertpapierkennung/-menge gebildet. `CashMovement.account_id`, `movement_type` und Valuta/Datumsart werden nicht berücksichtigt. Der Comdirect-Finanzreport erzeugt weiterhin keine strukturierten `bank_reference`, `purpose` und `counterparty` für die betreffenden Geldzeilen; die Referenz-/Textvergleiche aus 4.13 können dort daher unbekannt bleiben. Dies ist relevant für Meldungen wie „same economic signature“ trotz unterschiedlichem Konto oder unterschiedlicher Buchungsart. Abschnitt 4.14 ist der nächste konkrete Parserauftrag; synthetische Regressionen und feldbezogene Fundstellen sind wie dort beschrieben erforderlich.

Abschnitt 5.1 (ING, Baader, Deka, FNZ/finvesto) bleibt ein nachgelagerter Bestandsaufnahme- und Einzelauswahlauftrag. Keine breite Handlerfreigabe oder pauschale Layoutimplementierung.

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
14. Dublettenwarnung im Finanzreport: Konto über `account_id` vergleichen, Buchungsart berücksichtigen; Buchungsreferenz, Vorgang und Buchungstext der Zeilen „Übertrag / Überweisung“ und „Entgelte“ strukturiert ausgeben (V10-97, siehe 4.14).
15. Comdirect-Finanzreport 2016–2022: Buchungsreferenz in allen Layoutvarianten ausgeben (nicht in den Wertpapiernamen übernehmen) und den Abschnitt der Visa-Kreditkarte samt Fremdwährungsangaben erkennen oder ausdrücklich melden (siehe 4.15).
16. Comdirect-Finanzreport bis etwa 2013 mit Depotbestand: Report nicht mit `ValueError` abbrechen, sondern die belegte Stammnummer („Ihre Kontonummer“) als Depotnummer ausgeben bzw. eine Meldung liefern; Kreditkarten-Kontoname und -nummer ohne Saldo-/Limittext (siehe 4.16).
17. Kontoabschnitte als Vertragsbaustein, Vollständigkeitsprüfungen und kein Gesamtabbruch – bankübergreifend, damit auch künftige Layouts sichtbar statt still fehlschlagen (siehe 4.17; vorrangig vor 4.14–4.16).
18. Comdirect-Finanzreport 2012–2014, Kartenabschnitte: 15-stellige Kartenreferenz als `bank_reference` und Buchungstext als `purpose` ausgeben (siehe 4.21; umgesetzt in 0.10.4).
19. Comdirect-Steuermitteilungen zum (fiktiven) Verkauf von Investmentfonds samt Storno als Steuermitteilung ohne Bestandswirkung ausgeben (siehe 4.22; umgesetzt in 0.10.5).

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

### 4.14 Finanzreport: Fehlalarm `POSSIBLE_DUPLICATE` bei verschiedenen Konten (V10-97)

**Befund (10. November 2026, Nutzerbeleg „Finanzreport Nr. 10 per ‹Datum›“, Layout mit Buchungstag/Valuta/Vorgang/Referenz je Zeile; installierter Parser in `.venv`, nur gelesen):** Zwei Zeilen mit Buchungstag ‹Datum› und Betrag ‹Betrag› werden als mögliche Dublette gemeldet („… have the same economic signature; Referenz/Text unbekannt oder gleich.“). Sie sind verschieden:

| Merkmal | Ereignis 1 | Ereignis 2 |
|---|---|---|
| Konto (`CashMovement.account_id`) | Girokonto (…2400) | Verrechnungskonto (…2440) |
| `CashMovement.account_ref` | leer | leer |
| `CashMovement.movement_type` | `OTHER` | `FEE_DEBIT` |
| Valuta laut Zeile | ‹Datum› | ‹Datum› |
| Vorgang laut Zeile | „Übertrag / Überweisung“ | „Entgelte“ |
| Referenzzeile | 1M2C… | 132C… |
| Buchungstext | „Uebertrag auf Verrechnungskonto“, Empfänger, IBAN, BIC | „Verwahrentgelt ‹Wertpapier›, WKN …, gem. Abrechnung“ |
| `bank_reference` / `purpose` / `counterparty` | `MISSING` / unbekannt / unbekannt | `MISSING` / unbekannt / unbekannt |

Ursachen:

1. `possible_duplicate_events` vergleicht Geldbewegungen über `(amount, currency, account_ref)`. Bei Finanzreportzeilen ist `account_ref` leer, das zugeordnete Konto steht in `account_id`. Bewegungen auf **verschiedenen Konten** gelten dadurch als gleich.
2. Buchungsart (`movement_type`) und Valuta gehen nicht in die Signatur ein.
3. Für diese Zeilen werden Referenz, Verwendungszweck und Gegenpartei nicht strukturiert ausgegeben (Referenzzeile und Text stehen nur im Zeilentext). Die Regel aus 4.13 kann deshalb nichts vergleichen und behält die Warnung bei.

Folge in V10: Jede Parserwarnung setzt den Kandidaten auf `needs_review`; eine referenzlose Reportzeile mit dieser Warnung kann weder automatisch noch über „Als neue Buchung übernehmen“ gebucht werden, sondern nur ignoriert oder zugeordnet – echte Buchungen gehen so verloren.

Die Prüfung bzw. der Handler soll:

- in der Signatur je Geldbewegung das Konto als `account_id`, ersatzweise `account_ref` verwenden; sind beide leer, bleibt das Konto unbekannt (Warnung möglich);
- `movement_type` und – sofern belegt – Valuta bzw. `event_date_type` in die Signatur aufnehmen; verschiedene belegte Werte sind keine Dublette;
- im Comdirect-Finanzreport je Zeile die Referenzzeile als `bank_reference` (Status nach 4.8) sowie Vorgang und Buchungstext nach 4.2 ausgeben, mindestens für „Übertrag / Überweisung“ (Empfänger/IBAN/BIC als Gegenpartei, Text als Verwendungszweck) und „Entgelte“ (Text als Verwendungszweck); „End-to-End-Ref.: nicht angegeben“ ist kein Verwendungszweck;
- danach gilt 4.13 unverändert (verschiedene belegte Referenz oder verschiedener Buchungstext → keine Warnung; fehlend bleibt unbekannt).

Zusätzliche Parserprüfungen (synthetische Fixtures nach dem Muster oben, keine echten Daten): gleiche Beträge am selben Tag auf zwei Konten → keine Warnung; gleiche Beträge, gleiches Konto, verschiedene Buchungsart → keine Warnung; gleiches Konto, gleiche Art, gleicher Tag, verschiedene Referenz → keine Warnung (4.13); vollständig gleiche Zeilen → Warnung bleibt (Regression); Referenz/Vorgang/Text der beiden Zeilenarten mit Fundstellen; JSON-Roundtrip.

### 4.15 Finanzreport 2016–2022: Referenzzeile, Wertpapiername und Kreditkartenabschnitt

**Befund (10. November 2026, Nutzerbelege im Web-Testprofil, installierter Parser 0.8.11, nur gelesen):** Die Buchungszeilen werden erkannt (Betrag, Datum, Konto), aber je nach Layoutjahr fehlen Referenz bzw. ganze Abschnitte:

| Beleg | Zeile | Parserausgabe | Soll |
|---|---|---|---|
| Nr. 9 per ‹Datum› (Girokonto) | Wertpapiere, Referenz `1CE16278N5942251/2` in einer Zeile | `bank_reference` `RECOGNIZED` | (korrekt, Referenzfall) |
| Nr. 10 per ‹Datum› (Girokonto) | Übertrag / Überweisung, Referenzzeilen `‹WKN›…` und `066/45165`, ‹Betrag› | Betrag erkannt, `bank_reference` `MISSING` | Referenz ausgeben |
| Nr. 10 per ‹Datum› (Verrechnungskonto) | Wertpapiere, Referenzzeilen `0Y5C1EPA0AVQ` und `5ZLK/2`, ISIN ‹ISIN›, ‹Betrag› | `bank_reference` `MISSING`; `security_name` = „0Y5C1EPA0AVQ 5ZLK/2 ISH.S.EUROP.MID 200 U.ETF“ | Referenz ausgeben; Name ohne Referenz |
| Nr. 9 per ‹Datum› (Visa-Karte 3756) | Barauszahlung ‹Betrag› (Betrag: ‹Betrag›, Kurs: 1,1335), Auslandsentgelt ‹Betrag› (Betrag in derselben Textzeile), Visa-Umsatz ‹Betrag› (‹Betrag›, Kurs 1,1355) | Abschnitt nicht erkannt, **keine** Buchung, **keine** Meldung; als Konten nur Giro, Tagesgeld, Verrechnung | Abschnitt erkennen oder mit Meldung ausweisen |

Der Handler soll, jeweils mit Feldfundstelle:

- **Referenz:** In allen Layoutvarianten die Referenzangabe unter „Vorgang“ als `bank_reference` ausgeben. Ab etwa 2019 steht sie auf zwei Zeilen (Buchungsreferenz und Kurzzeichen der Form `XXXX/n`); beide Teile in dokumentierter Form zusammenführen (z. B. mit Leerzeichen) und die Semantik nach 4.8 dokumentieren. Status `RECOGNIZED` nur bei eindeutigem Format, sonst `AMBIGUOUS`/`INVALID` mit Hinweis.
- **Wertpapiername:** Referenzzeilen nie in `security_name` übernehmen; der Name beginnt nach der Referenz und endet vor `WPKNR:`.
- **Kreditkartenabschnitt („Visa-Karte <Nummer>“):** Als eigenes `Account` mit Kartennummer (maskiert wie im Beleg), Kontoart Kreditkarte und Salden („Alter/Neuer Saldo“) ausgeben; Buchungen mit Buchungstag, Valuta, Vorgang, Referenz, Buchungstext und EUR-Betrag. Fremdwährungsangaben („Betrag: ‹Betrag› Kurs: 1,1335“) als Originalbetrag/-währung und `ExchangeRate` nach 4.1. Beträge am Ende einer Textzeile („… AUSLANDSENTGELT ‹Betrag›“) wie in 4.7 erkennen. **Aber:** Ein Betrag hinter „Betrag:“ ist der Fremdwährungsbetrag, nie der Buchungsbetrag – auch wenn er am Zeilenende steht und Währung/Kurs erst in der Folgezeile kommen. Befund im Report per ‹Datum› (Visa-Karte 4019, Barauszahlungen in CRC): „… COLON 436 Betrag: -‹Betrag›“ / „CRC Kurs: 653,4200“ / „‹Betrag›“ wird als Buchung −‹Betrag› **EUR** ausgegeben, der EUR-Betrag ‹Betrag› fehlt (ebenso −‹Betrag› statt ‹Betrag›); Folge `BALANCE_MISMATCH`. Steht die Währung in derselben Zeile („Betrag: ‹Betrag›“ bzw. „Betrag: -‹Betrag› CRC Kurs:“), stimmt der EUR-Betrag. Testfall: beide Zeilenumbrüche, Ergebnis jeweils EUR-Betrag aus der eigenen Betragszeile, Fremdbetrag/-währung und Kurs als Zusatzangaben.
- **Nie still verwerfen:** Enthält die Kontoübersicht ein Konto oder eine Karte mit Saldo bzw. Umsätzen, deren Abschnitt nicht erkannt wird, eine Meldung (Schwere ERROR, z. B. `ACCOUNT_SECTION_UNRECOGNIZED`) mit Fundstelle ausgeben.

Zusätzliche Parserprüfungen (synthetische Fixtures je Layoutjahr 2016/2019/2022): Referenz einzeilig und zweizeilig; Wertpapierzeile mit zweizeiliger Referenz liefert Name ohne Referenz, WKN, ISIN; Kreditkartenabschnitt mit EUR- und USD-Umsatz, Auslandsentgelt im Fließtext, Salden; unbekannter Kontoabschnitt ergibt Meldung statt leerem Ergebnis; bisherige Layouts unverändert (Regression); JSON-Roundtrip.

**V10-Folge:** Kreditkartenkonten kennt das V10-Datenmodell noch nicht (Geldkonto-Unterarten nur Giro, Tagesgeld, Festgeld, Verrechnung); siehe V10-104.

### 4.16 Finanzreport bis 2013: Abbruch bei Depotbestand ohne Depotnummer; Kreditkartenkennung

**Befund (10. November 2026, 100 Original-Finanzreports 2007–2016 des Nutzers, installierter Parser 0.9.0, nur gelesen):**

- **42 von 100 Reports brechen vollständig ab** mit `ValueError("Finanzreport: Depotzuordnung ohne Depot- oder Kundennummer.")` (`comdirect.py`, Depotblock nach der Saldenprüfung). Diese Reports enthalten einen Depotbestand und in der Kontoübersicht „Depot +<Betrag>“, aber weder `Depotnummer` noch `Kundennummer`; belegt sind nur „Ihre Kontonummer: <Stammnummer>“ im Kopf und „Kontonummer <Stammnummer> / BLZ <BLZ>“ in der Fußzeile. Folge in V10: Der ganze Beleg liefert keine Kandidaten, auch keine Kontobuchungen.
- In den 27 Reports mit belegter Depotnummer ist diese gleich der Stammnummer (z. B. 7-stellig); V10 ordnet sie über die Depotkennung zu.
- Kreditkartenabschnitte (`AccountType.CREDIT_CARD`) tragen in `account_name` und `account_number` Saldo- bzw. Limittext, z. B. Name „Visa-Karte <Nr> Visa LimitEUR 1.000/Woche …“ und Nummer „<Nr> ‹Betrag›“; ältere Layouts liefern als Nummer „NR.“ oder „NR. <vollständige Kartennummer>“. Die Kennung ist damit je Report verschieden und für eine Zuordnung unbrauchbar.

Der Handler soll, jeweils mit Feldfundstelle:

- **Depot:** Fehlen Depot- und Kundennummer, die im Kopf belegte Stammnummer („Ihre Kontonummer“) als `depot_number` ausgeben und ihre Semantik dokumentieren (comdirect führt Konten und Depot unter derselben Stammnummer). Ist auch diese nicht belegt, keine Ausnahme werfen: Depot ohne Nummer bzw. Meldung (Schwere ERROR, z. B. `DEPOT_NUMBER_MISSING`) mit Fundstelle ausgeben und die Kontobuchungen des Reports trotzdem liefern.
- **Kreditkarte:** `account_name` als „Visa-Karte“ bzw. Kartenbezeichnung ohne Saldo/Limit, `account_number` nur als belegte (ggf. maskierte) Kartenkennung; Saldo und Limit in eigene Felder oder weglassen.

Zusätzliche Parserprüfungen (synthetische Fixtures): Altreport mit Depotbestand und nur „Ihre Kontonummer“ liefert Depot mit Nummer und alle Kontobuchungen; Report ohne jede Nummer liefert Meldung statt Ausnahme; Kreditkartenabschnitte mit Limit- und Saldozeile liefern saubere Name/Nummer; Regression der Layouts mit Depotnummer; JSON-Roundtrip.

**V10-Folge:** V10 schlägt bei nicht eindeutiger comdirect-Depotnummer Depots mit derselben Stammnummer (mit/ohne zweistellige Unterkontonummer) oder mit passendem Referenzkonto vor (V10-107); ohne Parserlieferung kommt der Beleg aber gar nicht bis zur Vorschau.

### 4.17 Kontoabschnitte, Vollständigkeit und kein Gesamtabbruch (bankübergreifend)

**Befund (10. November 2026, 238 Original-Finanzreports 2007–2026 des Nutzers, installierter Parser 0.9.1, nur gelesen, Prüfstand `scripts/parser_corpus.py`):** 89 Reports aus 2012–2020 liefern **gar kein Ergebnis**: `ParsedDocument` wirft `ValueError("account_id identities must be unique")`, weil die Abschnitte „Visa-Karte 3756“ und „Visa-Karte 4019“ je zweimal als `Account` ausgegeben werden (Kontoübersicht und Umsatzabschnitt). Damit fehlen auch alle Giro-, Tagesgeld- und Verrechnungsbuchungen dieser Reports. Bis 0.8.11 brachen stattdessen 42 Reports mit `Depotzuordnung ohne Depot- oder Kundennummer` ab (4.16). Ein einzelner unklarer Abschnitt darf nie den ganzen Beleg verwerfen.

Ziel ist ein Vertrag, der die Abschnittslogik für alle Kontoauszugs-/Reportformate offenlegt, sodass Fehler eines neuen Layouts als konkrete Meldung erscheinen statt als fehlende oder falsche Buchungen.

1. **Kein Gesamtabbruch.** Verletzungen von Eindeutigkeit oder Abschnittszuordnung werden je Abschnitt gemeldet (Schwere ERROR, Fundstelle), der Rest des Belegs wird geliefert. Konten/Karten, die in Kontoübersicht und Umsatzabschnitt erscheinen, sind **ein** `Account` (gleiche Kennung → gleiches Konto, Fundstellen aus beiden Stellen). Ausnahmen im Handler werden in eine Meldung mit Fundstelle umgesetzt, nicht an V10 durchgereicht.
2. **Kontoabschnitt als DTO** (`AccountSection`, je Beleg und Konto/Karte genau einer): Überschrift im Original (mit Fundstelle), bereinigte Kennung (Kontoart, Name ohne Limit-/Dispo-/Saldotext, IBAN bzw. belegte Unterkontonummer, Karten-Endziffern), Seiten-/Zeilenbereich, Alter und Neuer Saldo (mit Datum), Liste der Ereignis-IDs. Jede Geldbewegung verweist auf genau einen Abschnitt. Zeilen wie „ec Tages-/Wochenlimit …“, „Visa Tageslimit …“, „Dispositionskredit …“ gehören zur Überschrift, nie zu Name oder Kontonummer. Ein Abschnitt reicht von seiner Überschrift bis zur nächsten Abschnittsüberschrift oder zum belegten Abschnittsende.
3. **Zeilenabdeckung.** Jede Textzeile innerhalb eines Abschnitts ist entweder Teil einer Buchung, Kopf-/Fußzeile, Saldo- oder bekannter Hinweistext. Bleiben Zeilen mit Betrag übrig, Meldung `SECTION_UNCONSUMED_AMOUNT` mit Fundstelle je Zeile. Beträge hinter „Betrag:“ sind Fremdwährungsangaben (4.15), nie Buchungsbeträge.
4. **Saldo je Abschnitt.** Alter Saldo + Summe der Abschnittsbuchungen = Neuer Saldo, exakt; Abweichung als `BALANCE_MISMATCH` mit Bezug auf **den Abschnitt** (nicht den Beleg).
5. **Kontoübersicht gegen Abschnitte.** Jedes Konto bzw. jede Karte der Kontoübersicht hat einen Abschnitt (oder ist belegt umsatzlos), Saldo laut Übersicht = Neuer Saldo des Abschnitts; fehlende/zusätzliche Abschnitte als Meldung.

Zusätzliche Parserprüfungen (synthetische Fixtures je Layoutfamilie 2008, 2014, 2019 und aktuelles Layout): zwei Karten in Übersicht und Umsatzteil ergeben je ein Konto; Abschnitt mit unbekannter Überschrift liefert Meldung und die übrigen Abschnitte vollständig; übrig gebliebene Betragszeile wird gemeldet; Saldoabweichung hängt am Abschnitt; Limitzeilen nicht im Namen; JSON-Roundtrip; Regression bisheriger Layouts.

**Abnahme zusätzlich am lokalen Prüfstand:** `scripts/parser_corpus.py` gegen die Originale des Nutzers (lokal, nicht im Repository) darf gegenüber dem letzten Basislauf in keiner Kennzahl schlechter werden (gelesen, abgebrochen, Abschnitte mit stimmigem Saldo, Meldungen ERROR). Ergebnis als Übergabe (nur Kennzahlen je Jahr, keine Beträge oder Kennungen).

**V10-Folge:** V10-108 (Prüfstand, Update-Sperre), V10-109 (Saldenkette je Konto über Belege), V10-110 (Zuordnung je Abschnitt statt je Buchung, Salden-Anschluss als Vorschlag).

### 4.18 Finanzreport bis etwa 2013: Folgezeilen einer Buchung gehen verloren

**Befund (11. November 2026, Layout laut Nutzer, synthetisch nachgebaut, installierter Parser 0.10.0, Pfad `layout_path = legacy`, nur gelesen):** Die Kontoabschnitte werden über die Überschrift korrekt erkannt („Girokonto ec Tages-/Wochenlimit“ mit Limit-/Dispozeilen, danach „Umsätze EUR“, „Buchungstag Valuta Soll / Haben“, „Alter Saldo“; ebenso „Tagesgeld PLUS“ und „Tagesgeldkonto“), Beträge und Konten stimmen. Die Buchung steht jedoch als

```text
Übertrag/Überweisung ‹Datum› ‹Datum› ‹Betrag›
MAX MUSTER
ÜBERTRAG AUF TAGESGELD PLUS
```

und die beiden Folgezeilen fehlen vollständig: `purpose` ist nur „Übertrag/Überweisung“, `counterparty` unbekannt, und der Belegausschnitt der Buchung enthält die Folgezeilen nicht. Damit ist der Originaltext weder erhalten noch durchsuchbar.

Der Handler soll, jeweils mit Feldfundstelle:

- **Folgezeilen zuordnen:** Zeilen nach einer Buchungszeile bis zur nächsten Buchungszeile, „Neuer Saldo“, der nächsten Abschnittsüberschrift oder einer Seitenkopf-/Fußzeile gehören zu dieser Buchung und stehen vollständig im Belegausschnitt.
- **Vorgang, Gegenpartei, Text nach 4.2/4.14:** Die Zeilenart vor den Daten („Übertrag/Überweisung“, „Lastschrift Einzug“ …) als Vorgang; Folgezeilen als Buchungstext bzw. `purpose`; Gegenpartei nur, wenn sie im Layout eindeutig belegt ist, sonst unbekannt (nicht raten). Referenzzeilen nach 4.15.
- **Abdeckung nach 4.17 Punkt 3:** Nicht zugeordnete Textzeilen innerhalb eines Abschnitts nicht still verwerfen.

Zusätzliche Parserprüfungen (synthetische Fixtures, Platzhalternamen, keine echten Daten): Altlayout mit Girokonto-Kopf samt Limit-/Dispozeilen und je einer Buchung mit zwei Folgezeilen in Girokonto, „Tagesgeld PLUS“ und „Tagesgeldkonto“; Folgezeilen im `purpose` und im Belegausschnitt; Buchung ohne Folgezeile unverändert; umsatzloser Abschnitt (z. B. „Verrechnungskonto“ nur mit „Alter Saldo <Datum> ‹Betrag›“ / „Neuer Saldo <Datum> ‹Betrag›“) bleibt ein Konto mit beiden Salden, ohne Buchung und ohne Meldung (heute bereits korrekt, Regression); letzte Buchung vor „Neuer Saldo“ und vor einem Seitenwechsel; Saldo je Abschnitt stimmig; Regression der übrigen Layouts; JSON-Roundtrip.

**V10-Folge:** Keine Codeänderung nötig; V10 übernimmt `purpose`, Gegenpartei und Belegausschnitt bereits. Nach Pin-Update Suche nach dem Buchungstext im Web-Testprofil prüfen.

### 4.19 Finanzreport 2008/2009: Überschriften im Buchungstext beenden den Girokontoabschnitt

**Befund (11. November 2026, Original-Reports Nr. 11 per ‹Datum› und Nr. 12 per ‹Datum› des Nutzers, installierter Parser 0.10.0, nur gelesen):** Der Parser erkennt Kontoüberschriften auch in Folgezeilen von Buchungen und wechselt dort den Abschnitt.

- **Visa-Zeile im Buchungstext:** Im Girokonto stehen Kartenabrechnungen als Folgezeile der Form „VISA-… <Kartennummer>“ (Visa-Umsätze wurden damals vom Girokonto abgebucht; einen Visa-Abschnitt gibt es in diesen Reports nicht). Jede solche Zeile wird als Kreditkartenabschnitt gelesen: Report 2009 liefert ein Konto „Visa-Karte“ mit voller Kartennummer, fünfmal `ACCOUNT_SECTION_UNRECOGNIZED` mit verworfenen Girobuchungen, nur 6 statt aller Girobuchungen, und vier Girobuchungen (Übertrag ‹Betrag›, ‹Betrag›, ‹Betrag›, Auszahlung GAA ‹Betrag›) hängen am Konto „Visa-Karte“. Report 2008: 17 Girobuchungen am Konto „Visa-Karte“. Die Zeile „Visa Tageslimit“ im Girokonto-Kopf gehört ebenfalls nicht zu einer Karte.
- **„Girokonto“ als Textfortsetzung:** „Übertrag/Überweisung ‹Datum› ‹Datum› ‹Betrag›“ / „Monatliche Gutschrift fuer Ihr“ / „Girokonto“ – die dritte Zeile wird als neue Girokonto-Überschrift gelesen.
- Folge in V10: Diese Buchungen erscheinen mit „Geldkonto nicht zugeordnet“, weil das Scheinkonto „Visa-Karte“ keinem V10-Konto entspricht; die verworfenen Buchungen fehlen ganz.
- **Umfang über alle 238 Original-Reports 2007–2026 (Parser 0.10.0, nur Kennzahlen):** Kein Abbruch. Scheinkonto „Visa-Karte“ mit voller Kartennummer in 2007 (6 Reports), 2008 (9), 2009 (5). Als Kreditkartenabschnitt verworfene Girobuchungen mit „VISA-…“-Zeile: 2007–2017, z. B. 2010: 15, 2011: 7, 2012: 8, 2013: 6, 2014: 27, 2015: 13, 2016: 3, 2017: 2 Buchungen. Zusätzlich `INCOMPLETE_BOOKING` (Buchungsblock ohne Betrag) gehäuft 2012: 18, 2013: 330, 2014: 111, 2015: 11; `BALANCE_MISMATCH` 2012: 1, 2013: 13, 2014: 2 Abschnitte; `HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED` an Saldozeilen 2008–2014. **Ab 2018 keine dieser Meldungen.**

Der Handler soll:

- **Abschnittsbeginn nur am belegten Abschnittskopf:** Eine Kontoüberschrift (Girokonto, Tagesgeld PLUS, Tagesgeldkonto, Verrechnungskonto, Visa-Karte …) beginnt nur dann einen Abschnitt, wenn ihr – nach optionalen Kopfzeilen wie „ec Tages-/Wochenlimit“, „Visa Tageslimit“, „Dispositionskredit“ samt Betragszeilen – „Umsätze EUR“ bzw. „Umsätze“ folgt (danach „Buchungstag …“ oder „Alter Saldo“). Innerhalb eines Abschnitts sind solche Wörter Buchungstext und gehören nach 4.18 zur laufenden Buchung.
- **Seitenwechsel:** „Umsätze (Fortsetzung)“ setzt den laufenden Abschnitt fort und beginnt keinen neuen.
- **Kreditkarte nur mit eigenem Abschnitt:** Ein Kreditkartenkonto entsteht nur aus einem Visa-Abschnitt mit eigenem Kopf und Umsätzen, nie aus einer Buchungsfolgezeile; die Kartennummer bleibt dann Buchungstext (maskiert nach 4.16).
- **Vollständigkeit nach 4.17:** Summe der Abschnittsbuchungen = Neuer Saldo − Alter Saldo; keine Buchung eines erkannten Abschnitts darf verworfen werden.

Zusätzliche Parserprüfungen (synthetische Fixtures, Platzhalternamen, maskierte Kartennummer): Girokonto-Kopf mit Limit-/Visa-Tageslimit-/Dispozeilen; Buchung mit Folgezeile „VISA-… ****1234“; Buchung mit Folgezeilen „Monatliche Gutschrift fuer Ihr“ / „Girokonto“; Seitenwechsel mit „Umsätze (Fortsetzung)“; danach echte Abschnitte „Tagesgeldkonto“ und „Tagesgeld PLUS“. Erwartet: alle Buchungen im Girokonto, kein Kreditkartenkonto, keine `ACCOUNT_SECTION_UNRECOGNIZED`, Salden je Abschnitt stimmig; Regression der Layouts mit echtem Visa-Abschnitt (4.15); JSON-Roundtrip. Abnahme zusätzlich am lokalen Prüfstand (`scripts/parser_corpus.py`) ohne Verschlechterung.

**V10-Folge:** Keine Codeänderung nötig. Nach Pin-Update Reports 2008/2009 erneut zur Vorschau einreichen: alle Girobuchungen über die gebildete Giro-IBAN zugeordnet, kein Abschnitt „Visa-Karte“.

### 4.20 Alle Finanzreports 2007–2026 lesen und importierbar machen (Korpusanalyse Parser 0.10.2)

**Befund (11. November 2026, 238 eindeutige Original-Finanzreports 2007–2026 des Nutzers, installierter Parser 0.10.2, nur gelesen; Auswertung nur als Kennzahlen und maskierte Muster):** Kein Gesamtabbruch durch eine Ausnahme nach außen, aber nur 2007, 2018, 2019, 2021 und 2024 sind vollständig ohne ERROR-Meldung. ERROR-Meldungen gesamt: 135 `SECTION_UNCONSUMED_AMOUNT`, 70 `ACCOUNT_SECTION_UNRECOGNIZED`, 46 `HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED`, 25 `DEPOT_POSITIONS_UNRECOGNIZED`, 21 `HANDLER_EXCEPTION`, 17 `OVERVIEW_BALANCE_MISMATCH`, 10 `BALANCE_MISMATCH`; dazu 357 `INCOMPLETE_BOOKING` (Warnung, Buchung nicht übernommen). Gegenüber 0.10.0 weniger Buchungen in 2010, 2012, 2014, 2015, 2017, 2023 und 2025. Die V10-Vorschau ordnet die gelieferten Geldbewegungen bis auf 2 Fälle einem Konto zu; die Lücken entstehen im Parser.

Vorschläge in Umsetzungsreihenfolge (jeweils mit Feldfundstelle, synthetischen Fixtures je Layoutfamilie und Korpusvergleich ohne Verschlechterung):

1. **Belegausschnitt über Seitenwechsel (21 Reports 2010–2014 ganz verloren).** `HANDLER_EXCEPTION` entsteht ausschließlich in `evidence_page` (`comdirect.py`): Der Ausschnitt einer Buchung, die über einen Seitenwechsel läuft, kommt auf keiner einzelnen Seite vollständig vor („evidence excerpt does not occur in any PDF page“). Soll: Ausschnitt je Seite getrennt als mehrere Evidenzen (oder seitenübergreifende Evidenz mit Seitenbereich) bilden; Seitenkopf/-fuß („Kontonummer … / BLZ …“, „Umsätze (Fortsetzung)“) nicht in den Ausschnitt. Ein Evidenzfehler darf nie den ganzen Beleg verwerfen (4.17 Punkt 1).
2. **Betrag direkt am Empfängertext (Spaltenlayout „Ausgang/Eingang“ 2010–2014, Schwerpunkt 2013).** Die Betragsspalte verschmilzt ohne Leerzeichen mit dem Empfänger: Zeilenmuster „<Betrag><Text>“, z. B. „‹Betrag›VISA-…“. Folge: 279 der 357 `INCOMPLETE_BOOKING` (2013), `ACCOUNT_SECTION_UNRECOGNIZED` mit Ausschnitt „<Betrag><Text>“ und unverbrauchte Beträge. Soll: führenden vorzeichenbehafteten Betrag (`^[+-]\d{1,3}(\.\d{3})*,\d{2}(?=\S)`) in der ersten Textzeile nach Vorgang/Referenz als Buchungsbetrag lesen, Rest als Empfänger-/Buchungstext; nur wenn die Buchung sonst keinen Betrag hat.
3. **Buchungsbeginn nur am Datumspaar.** 56 Buchungen enthalten vor ihrem Betrag ein Datum im Text (z. B. „ABRECHNUNG <Datum>“, End-to-End-Referenz mit Datum, „<TT.MM>/<HH.MM>UHR“) und werden dort abgeschnitten. Soll: Eine Buchung beginnt nur mit zwei aufeinanderfolgenden reinen Datumszeilen (Buchungstag, Valuta) bzw. „Vorgang Datum Datum Betrag“ in einer Zeile, gefolgt von einer Vorgangszeile; Daten innerhalb von Textzeilen sind Text.
4. **Kontoüberschriften nur am Abschnittskopf (4.19, erweitert).** Zusätzlich zu den VISA-Zeilen 2007–2014 wird „Uebertrag auf Tagesgeld PLUS-Konto“ als Verwendungszweck (20 Fälle 2017–2026) und eine umbrochene Zeile „PLUS-Konto“ (6 Fälle 2014–2015) als Kontobereich gelesen; die folgenden Beträge bleiben unverbraucht. Soll: Regel aus 4.19 in allen Layoutfamilien (Überschrift nur mit folgendem „Umsätze …“ bzw. Tabellenkopf).
5. **Einzeiliges Depotbestandslayout 2009–2013.** Position steht als „<WKN> <Anzahl> <Kurs> EUR <Kurswert> <Kaufwert> <Gewinn/Verlust>“ mit Namen in der Folgezeile, danach „Gesamtkurswert …“, „Stückzinsen gesamt …“, „Gesamtwert …“ und die Steuerübersicht. Folge: 25 `DEPOT_POSITIONS_UNRECOGNIZED`; 2008–2009 werden Depot- und Steuerzeilen („Gesamtkurswert …“, „Gewinne/Verluste … (Verrechnungssaldo)“) als Buchungsblöcke gelesen (22 `HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED`). Soll: Layout als Snapshot mit Positionen erkennen; nach „Depot“/„Depotbestand“ keine Kontobuchungen mehr suchen; Steuerübersicht als Information.
6. **Visa-Abschnitte 2012–2013 und 2017–2020.** Köpfe „Visa-Karte <4 Ziffern> <Saldo>“ (11 Fälle 2012–2013) und „Visa-Karte <4 Ziffern> Visa Limit …“ (2017–2020) werden nicht als Kreditkartenabschnitt erkannt. Soll: nach 4.15/4.16 als Kreditkartenabschnitt mit `card_last_four`, Salden und Buchungen.
7. **Detailzeilen von Bargeldauszahlungen 2010–2014.** „EUR <Betrag> GEB.EUR <Betrag>“, „GA … BLZ… 0 <Betrag>“, „EUR <Betrag> ENTGELT <Betrag>“, „KURS: …“ werden als unverbrauchte Betragszeilen gemeldet. Soll: als Buchungstext der laufenden Auszahlung (Originalbetrag/Entgelt höchstens als Zusatzangabe), nie als eigene Buchung.
8. **Übersichtssaldo ≠ Abschnittssaldo 2014–2016 (17 Meldungen).** Tritt bei Girokonten mit Zeilen „Visa-Kartenabrechnung“ und „Auslandsentgelt“ auf; in V10 sperren diese Meldungen 376 Kandidaten. Ursache vor der Umsetzung an synthetischem Nachbau klären (vermutlich Abschnittsgrenze Giro/Visa oder Betrag der Abrechnungszeile dem falschen Abschnitt zugeordnet).
9. **Kursrichtung Fremdwährung (39 Warnungen).** Bleibt nach 4.15; kein Datenverlust.

**Abnahme:** `scripts/parser_corpus.py` gegen die 238 Originale ohne Verschlechterung in einer Kennzahl gegenüber 0.10.0 und 0.10.2; Ziel: keine `HANDLER_EXCEPTION`, keine `INCOMPLETE_BOOKING` mit belegtem Betrag, jeder Kontoabschnitt mit stimmigem Saldo oder begründeter Meldung. Ergebnis nur als Kennzahlen je Jahr.

**V10-Folge (kein Parserauftrag):** Auch fehlerfrei gelesene Reports ab 2015 sind in V10 nicht ohne Eingriff übernahmebereit: Reportzeilen **mit** Bankreferenz ohne Treffer (`FINANZREPORT_NO_MATCH`, 4.403 Kandidaten) verlangen eine Einzel- oder Sammelentscheidung, weil der Kern nur referenzlose Zeilen automatisch anlegt. Ob eindeutig zugeordnete Reportzeilen mit Referenz ebenfalls automatisch angelegt werden sollen, ist eine Kernentscheidung.

### 4.21 Kartenabschnitte 2012–2014: Kartenreferenz und Buchungstext (umgesetzt in Parser 0.10.4, 11. November 2026)

**Befund (V10-Messlauf nach V10-97/Nahdatum-Korrektur, Parser 0.10.3):** Die verbleibenden `POSSIBLE_DUPLICATE`-Sperren (2009: 2, 2013: 25, 2014: 4, 2023: 2 Kandidaten) stammen aus Kreditkartenabschnitten im Spaltenlayout („Buchungstag / Umsatztag / Vorgang / Referenz / Buchungstext“). Der Parser lieferte dort weder `purpose` noch `bank_reference`, obwohl jede Buchung eine 15-stellige Kartenreferenz in eigener Zeile nach dem Vorgang trägt. Mehrere Buchungen mit gleichem Tag und Betrag (z. B. „Wechselgeld-Sparen“) waren in V10 deshalb nicht unterscheidbar.

**Umsetzung (comdirect.py, `flush_booking`):** Für Buchungen in Kartenabschnitten wird eine einzelne Zeile aus genau 15 Ziffern als `bank_reference` mit Status `RECOGNIZED` und eigener Fundstelle ausgegeben, sofern keine andere Referenz erkannt wurde. Der Buchungstext (`purpose`) besteht aus den übrigen Textzeilen ohne Vorgangszeile (Textzeile unmittelbar vor der Referenz) und Referenz; erkannte Zeilen „Betrag: … <Währung>“ und „Kurs: …“ bleiben strukturiert (Originalbetrag, Wechselkurs) und gehören nicht zum Buchungstext. Andere Layouts, Girokonto-Buchungen und die Dublettensignatur bleiben unverändert.

**Prüfung:** `tests/unit/test_comdirect_finanzreport_420.py::test_421_card_section_2013_delivers_reference_and_purpose` (synthetisches 2013-Fixture, maskierte Kartennummer); Parsersuite 394 bestanden, Ruff sauber, Wheel 0.10.4 gebaut. Originalreports 2013 und 2014: alle Kartenbuchungen mit Referenz und Text, keine Parsermeldungen; Reports 2012 enthalten in den geprüften Stichproben keinen Kartenabschnitt. Korpusvergleich gegen 0.10.2 siehe `data/parser-corpus/4.21-0.10.4.json` (lokal).

### 4.22 Steuermitteilungen zum (fiktiven) Verkauf von Investmentfonds (umgesetzt in Parser 0.10.5, 12. November 2026)

**Befund (Gesamtmesslauf 12. November 2026):** 41 comdirect-Steuermitteilungen erkannte nur der Portfolio-Performance-Handler `portfolio-performance.comdirect/wertpapierverkauf` – als Verkauf mit negativer Stückbewegung und ohne Geldbewegung. V10 sperrte sie als `HANDLER_NOT_RELEASED`. Fachlich sind es Steuermitteilungen ohne Bestandswirkung: 23 fiktive Verkäufe zur Investmentsteuerreform (‹Datum›), 2 fiktive Verkäufe ohne Stundung wegen Umwandlung, 1 fiktiver Verkauf wegen steuerfreier Fusion, 10 Stornos solcher Mitteilungen sowie 5 Steuermitteilungen zu echten Fondsverkäufen (einschließlich Storno). Die zugehörigen Verkaufsabrechnungen liegen im Belegordner nicht vor.

**Umsetzung:** Neuer Handler `user.comdirect-ertraege/verkauf_investmentfonds_steuer` (Titel „Steuerliche Behandlung: [Storno -] [Fiktiver] Verkauf …“, vor den übrigen Steuertiteln geprüft). Ergebnis ist ein `TAX_NOTICE`-Ereignis ohne Geld- und Stückbewegung mit `TaxEvent.kind` `FICTIONAL_SALE`, `SALE` bzw. `…_REVERSAL`, Steuerbeträgen, ISIN/WKN samt Fundstellen und belegter (gestundeter) Steuerbemessungsgrundlage als `taxable_amount`. Echte Abrechnungen „Wertpapierverkauf“ bleiben beim Verkaufshandler. Die Allowlist enthält jetzt 43 Handler (Vertragstests angepasst); API `0.12`, Schema `1.13.0` unverändert.

**Prüfung:** Parsersuite 397 Tests bestanden (neu: fiktiver Verkauf, Storno, Fusion, echter Verkauf, Abgrenzung zur Verkaufsabrechnung), Ruff sauber, Wheel 0.10.5 gebaut. Originalbelege: 41 von 41 vom neuen Handler erkannt. Korpusvergleich der Finanzreports gegen 0.10.4: `data/parser-corpus/4.22-0.10.5.json` (lokal).

**V10-Folge (umgesetzt):** Pin auf 0.10.5. `SQLiteStore._is_tax_information_candidate` schließt den Handler aus: Die Mitteilungen sind reine Information, erzeugen weder Buchung noch Stückposition und werden nicht als offener Beleg (V10-117) abgelegt, weil es keine Ertragsbuchung als Ziel gibt. Regressionstest `test_fund_sale_tax_notice_is_information_without_booking_or_open_document`. Eine spätere Nutzung der gestundeten Bemessungsgrundlage bzw. der neuen fiktiven Anschaffungskosten für FIFO (V10-89) ist ein eigener Auftrag.

### 4.23 Zahlungsstatus und Geldbewegungssemantik für ING, FNZ, Deka und Baader

**Ziel:** V10-138–142 benötigen eine maschinenlesbare, quellenbelegte Unterscheidung zwischen tatsächlich gebuchter Kontobewegung und erwarteter Abrechnung. Der aktuelle Korpus zeigt bei ING/FNZ/Deka erwartete Beträge; Baader-Abrechnungen sind ebenfalls kein Nachweis einer Kontobuchung.

**Auftrag:** Bestehende DTO-Felder und Handlerausgaben inventarisieren. Falls der Vertrag die Bedeutung nicht bereits eindeutig ausdrückt, ergänze ein gemeinsames typisiertes Zahlungsmerkmal mit mindestens `ACTUAL`/`EXPECTED`/`UNKNOWN`, Betrag, Währung, Vorzeichen/Richtung, Buchungs- und Valutadatum (jeweils nullable) sowie eigener Evidenz je Feld. `ACTUAL` darf nur ausgegeben werden, wenn der Beleg eine ausgeführte Kontobuchung belegt; Abrechnung, voraussichtliche Gutschrift, Wiederanlage oder Settlement-Prognose bleibt `EXPECTED`. Unbekannte Semantik bleibt `UNKNOWN`, niemals implizit `ACTUAL`. Gebühren und Steuern müssen als Details oder eigene belegte Bewegungen unterscheidbar sein und dürfen nicht stillschweigend ein zweites Mal in den Nettobetrag eingehen.

**Abgrenzung:** keine bankspezifischen Fallbacks in V10 und keine Änderung der V10-Allowlist. Handler-/Layout-Erkennung und Bereitstellung tatsächlicher Kontoauszüge bleiben separate Parseraufträge (ING 5.1, FNZ V10-136, Deka V10-137, Baader Korpusklassifizierung). Kompatibilität für ältere DTO-/JSON-Daten dokumentieren.

**Prüfung/Abnahme:** synthetische positive und negative Fälle für tatsächliche Kontobuchung, erwartetes Settlement, Wiederanlage, unbekannten Status, fehlende Währung/Valuta, Gebühren/Steuern und widersprüchliche Fundstellen; JSON-Rundlauf, exakte Dezimalwerte, Parserregressionen und Wheel-/Versionsnachweis. Keine echten Belege ins Parserrepository.

**Stand Parser 0.11.0 (13. November 2026):** Vertrag umgesetzt – `CashStatus.UNKNOWN`, `CashMovement.status_evidence_ids` sowie `booking_date`/`value_date` mit je eigener Evidenz (Schema 1.15.0, API 0.13, additiv). Bestehende Handler unverändert; Inventar der Handlerausgaben in `portman-parsers/docs/PARSERAUFTRAG_STATUS.md`. Befüllung je Bank (ING/FNZ/Deka) bleibt in 5.1. V10 meldet `UNKNOWN` als eigenen, nicht tolerierten Prüfgrund `CASH_STATUS_UNKNOWN`.

### 4.24 Baader-Depotübertrag: Richtung und bekannte Gegenstellen

**Befund:** Im geprüften Baader-Korpus ist ein Ereignis `TRANSFER_IN` vorhanden; daraus sind weder ein vollständiges Depotpaar noch ein Abgang aus einem Quellbestand ableitbar.

**Auftrag:** Prüfe den aktuellen Transfervertrag. Er muss Richtung sowie Quell- und Zieldepot als getrennte, jeweils belegte optionale Angaben abbilden können; ergänzt werden Instrumentkennung, Stückzahl, Übertragstag und stabile Vorgangsreferenz samt feldbezogener Evidenz. Nicht im Beleg genannte Gegenstelle bleibt unbekannt. Kein `TRANSFER_OUT` und kein zweites Depot darf aus `TRANSFER_IN`, Kontonummernähnlichkeit oder Nachbartext geraten werden. Falls die heutige DTO-Struktur ein Feld nicht ausdrücken kann, erweitere sie versioniert und mit rückwärtskompatiblem JSON-Rundlauf.

**Abhängigkeit/Entscheidung:** Vor Parserfreigabe klärt V10 fachlich, ob ein belegter einseitiger Eingang gespeichert werden darf oder ob das vollständige Paar Pflicht ist (V10-143). Der Parservertrag muss beide belegten und unvollständigen Fälle verlustfrei transportieren, aber nicht die Buchungsregel entscheiden.

**Prüfung/Abnahme:** synthetische Fälle für Ein- und Ausgang, internes Paar, extern unbekannte Gegenstelle, Teilangaben, Teilübertrag, mehrdeutige Depotkennung und fehlende Referenz; Richtung darf nicht aus Vorzeichen allein hergeleitet werden. Fundstellen- und JSON-Rundlauf sowie bestehende Transferhandler-Regressionen bestehen.

**Stand Parser 0.11.0 (13. November 2026):** nur Befund. Richtung stammt aus dem Text „Depoteinlieferung“ ohne eigene Fundstelle; Quell-/Zieldepot sind nicht getrennt abbildbar. Vertragserweiterung erst nach der V10-Entscheidung in V10-143.

**Stand Parser 0.12.0 (14. November 2026):** Entscheidung V10-143: belegter einseitiger Eingang darf gespeichert werden. Vertrag umgesetzt – `FinancialEvent.transfer_details` (`SecurityTransferDetails`) mit Richtung, Quell-/Zieldepot, ISIN, vorzeichenloser Stückzahl, Übertragstag und Referenz, je optional mit eigener Fundstelle (Schema 1.16.0, API 0.14, additiv). Baader befüllt Richtung aus dem Titel und das eigene Depot als Ziel bzw. Quelle; die nicht genannte Gegenstelle bleibt unbekannt. Buchung in V10 offen (V10-143).

### 4.25 Depotberichte: Stichtag, Positionen und Vollständigkeit

**Ziel:** V10-140 und V10-144 benötigen eine belastbare Trennung zwischen Stichtagsbestand und Buchungsereignis. Prüfe die vorhandenen `DepotSnapshot`-/Positionsfelder und ergänze nur fehlende Semantik.

**Auftrag:** Der Parservertrag muss Reportstichtag mit Evidenz, Depotkennung, Positionen mit ISIN/WKN und exakter Stückzahl samt Einzelfeldbelegen transportieren. Bewertungsbetrag und Bewertungswährung sind optionale, unabhängig belegte Felder. Zusätzlich muss ausdrücklich erkennbar sein, ob der Beleg die vollständige Depotliste für diesen Stichtag beansprucht (`complete`/`incomplete`/`unknown`) und worauf diese Aussage beruht. Eine fehlende Position ist nur bei belegter Vollständigkeit als Abwesenheit interpretierbar; fehlende Felder bleiben unbekannt. Ein Snapshot ist kein Kauf, Verkauf oder Cashumsatz.

**Prüfung/Abnahme:** synthetische Fälle mit vollständigem und partiellem Bericht, fehlendem Stichtag, unbekanntem Instrument, fehlender Stückzahl, mehreren Währungen und nicht ausgewiesener Position; kein Parserereignis darf aus Bewertungszeilen eine Buchung erzeugen. JSON-Rundlauf und Regression aller bisherigen Finanzreport-/Snapshot-Handler.

**Stand Parser 0.11.0 (13. November 2026):** Vertrag umgesetzt – `DepotSnapshot.completeness` (`COMPLETE`/`INCOMPLETE`, sonst unbekannt) mit Pflichtfundstelle. **Parser 0.11.1:** comdirect-Finanzreport, Deka und Baader setzen `COMPLETE` mit der Gesamtwertzeile als Fundstelle, wenn Gesamtwert = exakte Positionssumme (comdirect zusätzlich ohne unerkannte Positionszeile); lokaler Korpus 183/35/13 vollständig. V10 übernimmt einen Stichtagsbestand nur noch bei `COMPLETE` (sonst Prüfgrund `DEPOT_LIST_COMPLETENESS_UNKNOWN`).

### 4.26 Steuerinformation: Steuerjahr und Zuordnungsbelege

**Ziel:** V10-142 benötigt für Baader-Vorabpauschalen stabile Steuerfakten, ohne eine Zahlung oder Stückbewegung zu erfinden.

**Auftrag:** Bestehende Steuer-DTOs für Baader `ADVANCE_TAX` gegen V10-Vertrag abgleichen. Steuerjahr, Beleg-/Steuertag, Instrumentkennung, Steuerbetrag je Steuerart und optionale Depot-/Steuerbezugkennung müssen getrennt und mit Evidenz transportiert werden. Nicht ausgewiesene Werte bleiben nullable/unbekannt. Storno/Korrektur muss als Bezug auf den Ursprung oder als klar typisierte Umkehr mit stabiler Referenz erkennbar sein. Nur tatsächlich im Beleg enthaltene Steuerdetails ausgeben; keine Steuerberechnung oder Zuordnung zu einer benachbarten Ausschüttung.

**Prüfung/Abnahme:** synthetische Fälle für Vorabpauschale, Korrektur/Storno, fehlendes Steuerjahr, fehlende/mehrdeutige ISIN/WKN, mehrere Steuerarten und fehlende Depotkennung; keine Geld- oder Stückbewegung, feldbezogene Evidenz, exakte Dezimalwerte und JSON-Rundlauf. Falls der bestehende Vertrag alle Felder schon mit dieser Semantik trägt, ist ein dokumentierter Nachweis statt einer unnötigen Schemaänderung ausreichend.

**Stand Parser 0.11.0 (13. November 2026):** teilweise. `TaxComponent.evidence_ids` ergänzt, Baader setzt die Fundstelle je Steuerart. **Parser 0.11.2:** Baader liest „Zahltag“ als Zufluss: `accrual_date` und Steuerjahr mit eigener Fundstelle (ohne Zahltag bleibt das Steuerjahr der Vorabpauschale unbekannt); kein erfundener Buchungstag mehr. Lokal geprüft an 9 Vorabpauschalen und 49 Dividenden (Steuerjahr unverändert). Nicht übernommen: Baader-„Steuertöpfe vorher/nachher“ (unvollständig für `TaxYearState`) und Zahlungszeitraum.

### 4.27 Finanzreport 2008/2009: Kennung „ID … / …“ ist keine Buchungsreferenz (offen, 14. November 2026)

**Befund (Nutzerbefund V10-132, Finanzreports 01/02 2009):** Wiederkehrende Lastschriften tragen in alten Finanzreports jeden Monat dieselbe Kennung der Form „ID <Ziffern> / <Ziffern>“ (Mandats-/Gläubigerbezug). Der Parser liefert sie als `bank_reference` mit Status `RECOGNIZED`. Sie bezeichnet aber keinen einzelnen Vorgang; gleiche Kennung an verschiedenen Buchungstagen sind verschiedene Buchungen. V10 fängt das seit V10-132 ab (gleiche Referenz in Finanzreport-Buchungen an verschiedenen Buchungstagen gilt als nicht eindeutig).

**Auftrag:** Diese Kennung nicht als vorgangsbezogene Buchungsreferenz mit `RECOGNIZED` ausgeben. Vorschlag: Text unverändert in `purpose`/Originaltext belassen und `bank_reference` unbekannt lassen, oder als eigene, klar typisierte Mandats-/Wiederholungskennung mit Fundstelle transportieren. Keine Ableitung einer Referenz aus Datum oder Betrag.

**Prüfung/Abnahme:** synthetische Finanzreports mit derselben Kennung in zwei Monaten (zwei Buchungen, keine gemeinsame `RECOGNIZED`-Referenz), eine echte Buchungsreferenz späterer Layouts bleibt `RECOGNIZED`; Korpusvergleich 2007–2010 gegen den aktuellen Pin (nur Zählungen).

## 5. Arbeitsphase B: einzeln ausgewählte V10-31-Formate

Nach Auswahl eines konkreten Kandidaten:

1. Dokumenttyp, Layoutvariante, erwartete Ereignisse und bekannte Abgrenzungen im Parser dokumentieren.
2. Den bestehenden Handler und die vorhandenen generischen Extraktoren verwenden. Keine bank-/layoutspezifischen Fallback-Ketten ohne belegte Notwendigkeit.
3. Nur die ausgewählte Variante implementieren und im Registry-/Capability-Vertrag gezielt aufführen.
4. Bei nicht unterstützten oder mehrdeutigen Layouts einen klaren Status/Hinweis liefern; nicht mit Teilwerten ein vollständiges Ereignis vortäuschen.
5. Für jeden neuen unterstützten Ereignistyp Feldherkunft und Bedeutung dokumentieren, einschließlich Geldbewegung gegenüber Gebühren-/Steuerdetails, damit V10 keine Details als zusätzliche Bestandsbewegung missversteht.

Eine Formatfreigabe ist jeweils auf die nachgewiesene Layoutvariante beschränkt. Andere Dateien derselben Bank oder desselben Dokumenttitels gelten dadurch nicht automatisch als unterstützt.

### 5.1 Folgeauftrag nach Abschluss der offenen V10-Kernaufgaben: ING, Baader, Deka und FNZ

#### Abgeleitete V10-Aufträge für Buchungs-Handler

Die Korpusbefunde sind noch keine Freigabe. Die V10-Implementierung ist in [TASKS.md](TASKS.md) auf einzelne Vorgänge aufgeteilt: **V10-138** ING-Kauf/Verkauf/Dividende; **V10-139** FNZ-Abrechnungen mit tatsächlichem Kontoumsatz; **V10-140** Deka-Quartalsberichte und Snapshots; **V10-141** Baader-Dividenden/Storno; **V10-142** Baader-Vorabpauschale; **V10-143** Baader-Depotübertrag; **V10-144** Baader-Bestands-Snapshots. Die erforderliche Parser-Vertragsprüfung ist separat in **4.23–4.26** beschrieben (Zahlungsstatus, Übertragsrichtung, Snapshotvollständigkeit und Steuerbelege). Jeder V10-Auftrag trennt Implementierung, automatische Prüfung und Nutzerprüfung. Erwartete Cashbeträge (`EXPECTED`) dürfen nie als tatsächlich gebuchte Geldbewegung übernommen werden. Parserlücken und fachliche Vorbedingungen sind Sperren; vor abgeschlossener Prüfung wird keine Allowlist erweitert. Parser-Aufgaben in diesem Dokument bleiben davon getrennt.

#### ING-Korpusbefund (13. November 2026, read-only)

Ausgewertet wurde der Nutzerordner mit dem installierten Parser 0.10.8. Vorhanden: 558 PDFs, davon 451 unterschiedliche Inhalte (107 identische Kopien), eine CSV und keine Archive. 450 eindeutige PDFs ließen sich vollständig extrahieren und parsen. Eine Datei blockierte wiederholt länger als 60 Sekunden in der Extraktion und wurde isoliert: eine `Information_*.pdf`; ihr Inhalt wurde nicht geprüft. Von den 450 abgeschlossenen Dateien wurden 350 erkannt und 100 nicht erkannt. Handler/Ereignisse: `kauf` 228 BUY, `verkauf` 9 SELL, `dividendengutschrift` 107 DIVIDEND; 6 `jahresdepotauszug` ohne Ereignis. Aggregierte Parserhinweise: 56 `ING_ENTGELT_UEBERNOMMEN`, 14 `ING_WIEDERANLAGE`, 24 `ING_FX_ZWISCHENSUMME`, 24 `ING_FX_ABWEICHUNG`. Keine Parse-Ausnahmen auf den 450 abgeschlossenen Dateien. Diese Zählung ist keine semantische Abnahme; die CSV wurde nicht geprüft.

Mindestens 20 Dateien, deren Name `Depotauszug` ausweist, sowie zwei `Bestandsveraenderung`-Belege, eine `Ertragsabrechnung`, eine `Wertpapier_Terminsache` und mehrere Girokontoauszüge wurden nicht erkannt. Weitere nicht erkannte PDFs haben undurchsichtige Postbox-Dateinamen und benötigen Inhaltsklassifizierung. V10 lässt ING-Kauf, Verkauf, Dividende, Vorabpauschale, Steuerverrechnung und Jahresdepotauszug in die Vorschau; keiner dieser Handler steht aktuell in `V10_BOOKING_HANDLER_KINDS`. Die Parserereignisse lösen daher keine Buchung aus.

**Folgearbeit:** (a) Extraktionshänger diagnostizieren und sicherstellen, dass ein einzelner problematischer Beleg den Batch nicht stoppt; (b) nicht erkannte ING-Typen layoutbezogen klassifizieren, besonders Depot- und Giroauszüge; (c) für ausgewählte Typen tatsächliche Geldbewegung von erwarteter Abrechnung, Gebühren/Steuern und Stückbewegung trennen und V10-Zielbelege bestimmen; (d) Buchungsfreigabe und Rücknahme pro Dokumenttyp einzeln spezifizieren; (e) Warnungen zu Entgeltübernahme, Wiederanlage und Fremdwährungsbeträgen mit synthetischen positiven/negativen Fixtures prüfen. Bis zur Einzelentscheidung keine pauschale Allowlist-Freigabe. Originalbelege und Kontodaten bleiben außerhalb des Repositories.


Der Nutzer hat zusätzlich beauftragt, nach Abschluss der offenen V10-Kernaufgaben die Parserhandler für ING, Baader, Deka und FNZ/finvesto zu vervollständigen. Das ist ein nachgelagerter Parserauftrag; es ändert weder die aktuelle V10-Allowlist noch die bereits beschränkte V10-31-Freigabe für Baader-Wertpapierabrechnungen als BUY/SELL-Zweitbeleg.

Erster Liefergegenstand dieses Folgeauftrags ist eine aktualisierte, reproduzierbare Bestandsmatrix aus dem tatsächlich gebundenen Parser-Wheel. Sie muss je gewünschter Quelle `plugin_id`, `handler_id`, ausführbaren Ereignistyp, erkannte Layoutvarianten, vorhandene synthetische Fixtures/Tests, aktuelle Datenfelder, V10-Nutzbarkeit und konkrete Lücken ausweisen. Bereits ausführbare Parserhandler sind nicht automatisch V10-freigegeben und werden nicht dupliziert. Besonders bei Baader bleibt das erwartete Settlement von einer tatsächlichen Kontobuchung getrennt.

Die Matrix muss für ING, Baader, Deka und FNZ konkrete Kandidaten mit positiven und negativen Layoutnachweisen benennen. Danach werden Dokumenttyp und Layoutvariante jeweils einzeln zur Umsetzung ausgewählt; bis zu dieser Einzelentscheidung keine pauschale Implementierung, Handlergruppenfreigabe oder V10-Allowlist-Erweiterung. Falls eine Layoutvariante einen neuen DTO-Vertrag benötigt, gelten zusätzlich die Versions-, Quellenbeleg-, Rundtrip- und Regressionserfordernisse dieses Auftrags.

#### Deka-Korpusbefund (13. November 2026, read-only)

Ausgewertet wurden 38 lose PDFs und 53 PDF-Einträge in zwei ZIP-Archiven (91 Vorkommen). Über Inhalts-Hashes dedupliziert blieben 69 PDF-Inhalte; 22 Vorkommen waren identische Wiederholungen. Der installierte Parser ist 0.10.8. 36 PDFs wurden als `user.deka-quartalsbericht/quartalsbericht` erkannt; 32 blieben ohne Handler. Eine Archiv-PDF ist passwortgeschützt und löste `PasswordProtectedPdfError` aus. Unter den erkannten Dokumenten enthielten 16 keine Ereignisse; die übrigen lieferten 85 `DIVIDEND` und 85 `REINVESTMENT`. Die 170 Geldbewegungen sind sämtlich `EXPECTED`; außerdem wurden 85 Stückbewegungen ausgegeben. Parsermeldungen: 52 `DEKA_TURNOVER_UNSUPPORTED`, 8 `DEKA_COST_INFORMATION_NOT_IMPORTED` und 1 `DEKA_QUANTITY_UNVERIFIED`. Gebühren- und Steuerkomponenten wurden nicht ausgegeben. CSV/XLSX-Dateien wurden nicht geparst; lokale Skripte im Ordner wurden nicht ausgeführt.

V10 kann Deka-Quartalsberichte als Vorschau darstellen, hat dafür aber keine Buchungsfreigabe. Die erwarteten Geldbeträge sind keine bestätigten tatsächlichen Kontoumsätze. Besonders die Meldung `DEKA_TURNOVER_UNSUPPORTED` weist auf Umsatz-/Bewegungsinformationen hin, die nicht vollständig als Ereignisse verfügbar sind; fehlende Kosteninformationen können Gebühren- oder Steuerdetails verändern. Eine direkte Buchung aus dem Depotbericht wäre daher nicht sicher.

**Folgearbeit:** (a) Warnungen `DEKA_TURNOVER_UNSUPPORTED`, `DEKA_COST_INFORMATION_NOT_IMPORTED` und `DEKA_QUANTITY_UNVERIFIED` anhand synthetischer Layoutfälle fachlich auflösen; (b) Ereignisse mit Quartalsbestand und echten Geldumsätzen abgleichen; (c) 32 nicht erkannte Dateien nach Typ/Layout klassifizieren, insbesondere Jahresabschlüsse und E-Postfach-Belege; (d) den passwortgeschützten Beleg als Einzelfehler behandeln und den restlichen Batch verarbeiten; (e) nur ausgewählte Parserlayoutvarianten und sichere V10-Zielverknüpfungen implementieren/freigeben, Rücknahme einschließen. Bis dahin keine pauschale Buchungs-Allowlist-Erweiterung. Echte Dokumente bleiben außerhalb des Repositories.

#### FNZ/finvesto-Korpusbefund (13. November 2026, read-only)

Installierter Parser: 0.10.8. Im Ordner liegen 22 lose PDFs und 4 ZIP-Postkörbe mit 241 PDF-Einträgen; insgesamt 263 PDF-Vorkommen. Bytehash-Deduplizierung über lose Dateien und Archive ergibt 150 unterschiedliche Inhalte (113 Wiederholungen). Alle 150 wurden extrahiert und verarbeitet; die vier ZIP-Dateien bestanden die ZIP-Prüfung. CSV-Dateien gibt es in diesem Ordner nicht.

Erkannt wurden 38 `fnz.finvesto/umsatzabrechnung` und 20 `fnz.finvesto/depotauszug`. Die Umsatzabrechnungen ergaben 50 BUY, 21 DIVIDEND und 21 REINVESTMENT; 20 Depotauszüge hatten erwartungsgemäß kein Ereignis. 84 Inhalte wurden nicht erkannt: 37 Onlineauszüge, 5 Kosteninformationen, 4 VL-Informationen sowie 38 weitere bzw. per Dateiname nicht sicher klassifizierbare Dokumente. Acht PDFs brachen mit `FnzFinvestoParseError` ab. Dokumentmeldungen: 15 `DEPOT_TOTAL_MISSING` (WARNING), 6 `DEPOT_TOTAL_MISMATCH` (ERROR). Die erkannten Ereignisse enthalten 92 Geldbewegungen, alle mit Status `EXPECTED`, 71 Stückbewegungen, 32 Gebührenkomponenten und 3 Steuerkomponenten.

V10 kann FNZ-Umsatzabrechnungen und Depotauszüge in der Vorschau darstellen, hat aber derzeit keine FNZ-Buchungsfreigabe. **Fachlich kritisch:** Die 92 Cash Movements sind `EXPECTED`, also keine bestätigten tatsächlichen Kontobewegungen. BUY, Dividendengutschrift und Wiederanlage dürfen nicht direkt als gebuchte Kontobewegung gebucht werden. Die Belege müssen mit tatsächlichen Kontoauszügen verknüpft werden; fehlende/abweichende Depotgesamtsummen brauchen layoutbezogene Ursachenanalyse.

**Folgearbeit:** (a) acht Parseabbrüche nach Typ/Layout analysieren und fehlertolerant isolieren; (b) die 84 nicht erkannten Inhalte, besonders Onlineauszüge und sonstige Postkorbtypen, klassifizieren; (c) `DEPOT_TOTAL_MISSING`/`DEPOT_TOTAL_MISMATCH` anhand synthetischer positiver und negativer Layoutfixtures prüfen; (d) für jede Ereignisart erwartete Abrechnung und tatsächliche Kontobewegung trennen, Zielverknüpfung/Dublettenschutz und Rücknahme spezifizieren; (e) erst danach einzelne V10-Buchungsfreigaben erwägen. Keine pauschale Allowlist-Freigabe. Originale bleiben außerhalb des Repositories.

#### Baader-Korpusbefund (13. November 2026, read-only)

Ausgewertet wurde der Nutzerordner lokal mit dem installierten Parser-Wheel 0.10.7; Originaldateien wurden nicht ins Repository kopiert und es fand kein V10-Datenbankimport statt. Der Ordner enthält 844 lose PDFs, 8 ZIP-Dateien und 4 CSV-Dateien. Die 304 eindeutigen Inhalte der losen PDFs lieferten 253 Handlererkennungen: 181 `wertpapierabrechnung` (176 BUY, 5 SELL), 49 `dividende`, 9 `vorabpauschale`, 9 `quartalsaufstellung`, 4 `jahresdepotauszug` und 1 `depotuebertrag`. Daraus entstanden 240 Ereignisse (BUY 176, DIVIDEND 48, ADVANCE_TAX 9, SELL 5, TRANSFER_IN 1, REVERSAL 1); 13 Bestandsdokumente enthielten erwartungsgemäß kein Buchungsereignis. 51 eindeutige lose PDF-Inhalte blieben ohne Erkennung. Der Lauf meldete 0 Parser-Ausnahmen und 0 Validierungsprobleme; diese Kennzahlen sind kein Beleg für semantische Korrektheit.

Die ZIP-Dateien enthalten zusätzlich 252 eindeutige PDF-Inhalte, die unter den losen PDFs fehlen. Alle blieben im gleichen Parserlauf ohne Erkennung. Die Dateititel deuten vor allem auf tägliche und monatliche Kontoauszüge, Zinsänderungen/-abrechnungen sowie Steuer- und Ertragsbelege. CSV-Dateien wurden nicht geprüft. 540 lose PDFs waren byteidentische Kopien und wurden für Parserkennzahlen dedupliziert.

Im V10-Adapter dürfen die zusätzlichen Baader-Handler eine Vorschau erzeugen; als Buchungsereignisse sind aktuell nur `wertpapierabrechnung` BUY/SELL freigegeben. V10-31 behandelt diese Abrechnungen als ausdrückliche Zweitbelege bei übereinstimmender bereits vorhandener Geld- und Stückbewegung, nicht als selbständige Buchung. Aus dem Korpuslauf folgt daher keine Freigabe für Dividenden, Steuerbelege, Überträge oder Bestände.

**Konkrete Folgearbeit:** (a) nicht erkannte lose und archivierte Layouts nach Dokumenttyp klassifizieren und den gewünschten Umfang festlegen; (b) für jeden ausgewählten Typ Buchungswirkung, Kontowährung, tatsächliche gegenüber erwarteter Zahlung, Depot-/Instrumentzuordnung und sichere V10-Zielverknüpfung getrennt spezifizieren; (c) nur ausgewählte Layoutlücken mit synthetischen positiven, negativen und mehrdeutigen Fixtures prüfen/implementieren; (d) optionales Lesen von PDFs aus ZIP-Archiven im Importwerkzeug separat spezifizieren, mit Inhalts-Deduplizierung gegen lose PDFs/andere Archive. CSV-Verarbeitung ist ein eigener Auswahlpunkt. Echte Baader-Originale dürfen nicht als Fixtures oder in die Doku übernommen werden.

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
