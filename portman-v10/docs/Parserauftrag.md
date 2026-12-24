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

**Nachtrag Parser 0.35.2:** Handlerausgaben erhalten Statusfundstellen und bei belegten Buchungs-/Valutadaten deren jeweilige Fundstellen. Portman-Vorschau und JSON-Codec bewahren die Werte; der SQLite-Roundtrip ist mit einem PBB-Kontoauszug geprüft.

### 4.24 Baader-Depotübertrag: Richtung und bekannte Gegenstellen (Parser umgesetzt in 0.12.0)

**Befund:** Im geprüften Baader-Korpus ist ein Ereignis `TRANSFER_IN` vorhanden; daraus sind weder ein vollständiges Depotpaar noch ein Abgang aus einem Quellbestand ableitbar.

**Auftrag:** Prüfe den aktuellen Transfervertrag. Er muss Richtung sowie Quell- und Zieldepot als getrennte, jeweils belegte optionale Angaben abbilden können; ergänzt werden Instrumentkennung, Stückzahl, Übertragstag und stabile Vorgangsreferenz samt feldbezogener Evidenz. Nicht im Beleg genannte Gegenstelle bleibt unbekannt. Kein `TRANSFER_OUT` und kein zweites Depot darf aus `TRANSFER_IN`, Kontonummernähnlichkeit oder Nachbartext geraten werden. Falls die heutige DTO-Struktur ein Feld nicht ausdrücken kann, erweitere sie versioniert und mit rückwärtskompatiblem JSON-Rundlauf.

**Abhängigkeit/Entscheidung:** Vor Parserfreigabe klärt V10 fachlich, ob ein belegter einseitiger Eingang gespeichert werden darf oder ob das vollständige Paar Pflicht ist (V10-143). Der Parservertrag muss beide belegten und unvollständigen Fälle verlustfrei transportieren, aber nicht die Buchungsregel entscheiden.

**Prüfung/Abnahme:** synthetische Fälle für Ein- und Ausgang, internes Paar, extern unbekannte Gegenstelle, Teilangaben, Teilübertrag, mehrdeutige Depotkennung und fehlende Referenz; Richtung darf nicht aus Vorzeichen allein hergeleitet werden. Fundstellen- und JSON-Rundlauf sowie bestehende Transferhandler-Regressionen bestehen.

**Stand Parser 0.11.0 (13. November 2026):** nur Befund. Richtung stammt aus dem Text „Depoteinlieferung“ ohne eigene Fundstelle; Quell-/Zieldepot sind nicht getrennt abbildbar. Vertragserweiterung erst nach der V10-Entscheidung in V10-143.

**Stand Parser 0.12.0 (14. November 2026):** Entscheidung V10-143: belegter einseitiger Eingang darf gespeichert werden. Vertrag umgesetzt – `FinancialEvent.transfer_details` (`SecurityTransferDetails`) mit Richtung, Quell-/Zieldepot, ISIN, vorzeichenloser Stückzahl, Übertragstag und Referenz, je optional mit eigener Fundstelle (Schema 1.16.0, API 0.14, additiv). Baader befüllt Richtung aus dem Titel und das eigene Depot als Ziel bzw. Quelle; die nicht genannte Gegenstelle bleibt unbekannt. Buchung in V10 offen (V10-143).

**Nachprüfung Parser 0.35.2:** synthetische Regressionen für Ein- und Ausgang bestätigen Richtung und getrennte, feldbezogene Transferangaben; nicht gedruckte Gegenstellen bleiben unbekannt.

### 4.25 Depotberichte: Stichtag, Positionen und Vollständigkeit

**Ziel:** V10-140 und V10-144 benötigen eine belastbare Trennung zwischen Stichtagsbestand und Buchungsereignis. Prüfe die vorhandenen `DepotSnapshot`-/Positionsfelder und ergänze nur fehlende Semantik.

**Auftrag:** Der Parservertrag muss Reportstichtag mit Evidenz, Depotkennung, Positionen mit ISIN/WKN und exakter Stückzahl samt Einzelfeldbelegen transportieren. Bewertungsbetrag und Bewertungswährung sind optionale, unabhängig belegte Felder. Zusätzlich muss ausdrücklich erkennbar sein, ob der Beleg die vollständige Depotliste für diesen Stichtag beansprucht (`complete`/`incomplete`/`unknown`) und worauf diese Aussage beruht. Eine fehlende Position ist nur bei belegter Vollständigkeit als Abwesenheit interpretierbar; fehlende Felder bleiben unbekannt. Ein Snapshot ist kein Kauf, Verkauf oder Cashumsatz.

**Prüfung/Abnahme:** synthetische Fälle mit vollständigem und partiellem Bericht, fehlendem Stichtag, unbekanntem Instrument, fehlender Stückzahl, mehreren Währungen und nicht ausgewiesener Position; kein Parserereignis darf aus Bewertungszeilen eine Buchung erzeugen. JSON-Rundlauf und Regression aller bisherigen Finanzreport-/Snapshot-Handler.

**Stand Parser 0.11.0 (13. November 2026):** Vertrag umgesetzt – `DepotSnapshot.completeness` (`COMPLETE`/`INCOMPLETE`, sonst unbekannt) mit Pflichtfundstelle. **Parser 0.11.1:** comdirect-Finanzreport, Deka und Baader setzen `COMPLETE` mit der Gesamtwertzeile als Fundstelle, wenn Gesamtwert = exakte Positionssumme (comdirect zusätzlich ohne unerkannte Positionszeile); lokaler Korpus 183/35/13 vollständig. V10 übernimmt einen Stichtagsbestand nur noch bei `COMPLETE` (sonst Prüfgrund `DEPOT_LIST_COMPLETENESS_UNKNOWN`).

### 4.26 Steuerinformation: Steuerjahr und Zuordnungsbelege (Parser umgesetzt, Nachprüfung 0.35.2)

**Ziel:** V10-142 benötigt für Baader-Vorabpauschalen stabile Steuerfakten, ohne eine Zahlung oder Stückbewegung zu erfinden.

**Auftrag:** Bestehende Steuer-DTOs für Baader `ADVANCE_TAX` gegen V10-Vertrag abgleichen. Steuerjahr, Beleg-/Steuertag, Instrumentkennung, Steuerbetrag je Steuerart und optionale Depot-/Steuerbezugkennung müssen getrennt und mit Evidenz transportiert werden. Nicht ausgewiesene Werte bleiben nullable/unbekannt. Storno/Korrektur muss als Bezug auf den Ursprung oder als klar typisierte Umkehr mit stabiler Referenz erkennbar sein. Nur tatsächlich im Beleg enthaltene Steuerdetails ausgeben; keine Steuerberechnung oder Zuordnung zu einer benachbarten Ausschüttung.

**Prüfung/Abnahme:** synthetische Fälle für Vorabpauschale, Korrektur/Storno, fehlendes Steuerjahr, fehlende/mehrdeutige ISIN/WKN, mehrere Steuerarten und fehlende Depotkennung; keine Geld- oder Stückbewegung, feldbezogene Evidenz, exakte Dezimalwerte und JSON-Rundlauf. Falls der bestehende Vertrag alle Felder schon mit dieser Semantik trägt, ist ein dokumentierter Nachweis statt einer unnötigen Schemaänderung ausreichend.

**Stand Parser 0.11.0 (13. November 2026):** teilweise. `TaxComponent.evidence_ids` ergänzt, Baader setzt die Fundstelle je Steuerart. **Parser 0.11.2:** Baader liest „Zahltag“ als Zufluss: `accrual_date` und Steuerjahr mit eigener Fundstelle (ohne Zahltag bleibt das Steuerjahr der Vorabpauschale unbekannt); kein erfundener Buchungstag mehr. Lokal geprüft an 9 Vorabpauschalen und 49 Dividenden (Steuerjahr unverändert). Nicht übernommen: Baader-„Steuertöpfe vorher/nachher“ (unvollständig für `TaxYearState`) und Zahlungszeitraum.

**Nachprüfung Parser 0.35.2:** Steuerkomponenten behalten ihre Belege; fehlender Zuflusstag lässt das Vorabpauschalenjahr unbekannt. Baader-Settlement bleibt `EXPECTED`, mit Status- und Valutafundstelle, ohne erfundenen Buchungstag. Die bankneutralen Verlustverrechnungsstände werden separat in `ParsedDocument.loss_offsets` abgebildet.

### 4.27 Finanzreport 2008/2009: Kennung „ID … / …“ ist keine Buchungsreferenz (umgesetzt in Parser 0.26.2)

**Befund (Nutzerbefund V10-132, Finanzreports 01/02 2009):** Wiederkehrende Lastschriften tragen in alten Finanzreports jeden Monat dieselbe Kennung der Form „ID <Ziffern> / <Ziffern>“ (Mandats-/Gläubigerbezug). Der Parser liefert sie als `bank_reference` mit Status `RECOGNIZED`. Sie bezeichnet aber keinen einzelnen Vorgang; gleiche Kennung an verschiedenen Buchungstagen sind verschiedene Buchungen. V10 fängt das seit V10-132 ab (gleiche Referenz in Finanzreport-Buchungen an verschiedenen Buchungstagen gilt als nicht eindeutig).

**Auftrag:** Diese Kennung nicht als vorgangsbezogene Buchungsreferenz mit `RECOGNIZED` ausgeben. Vorschlag: Text unverändert in `purpose`/Originaltext belassen und `bank_reference` unbekannt lassen, oder als eigene, klar typisierte Mandats-/Wiederholungskennung mit Fundstelle transportieren. Keine Ableitung einer Referenz aus Datum oder Betrag.

**Prüfung/Abnahme:** synthetische Finanzreports mit derselben Kennung in zwei Monaten (zwei Buchungen, keine gemeinsame `RECOGNIZED`-Referenz), eine echte Buchungsreferenz späterer Layouts bleibt `RECOGNIZED`; Korpusvergleich 2007–2010 gegen den aktuellen Pin (nur Zählungen).
### 4.28 ING-Jahresdepotauszug: Vollständigkeit der Depotliste ausweisen (umgesetzt in Parser 0.12.2)

**Befund (V10-161, Nutzerbefund ING-Depotauszug Stichtag ‹Datum›, installierter Parser 0.12.1, nur gelesen):** Handler `user.ing-wertpapiere`/`jahresdepotauszug` liefert Stichtag, Depot und alle Positionen mit ISIN und Stückzahl; V10 ordnet Depot und Instrumente eindeutig zu. `ING._statement` prüft bereits Positionssumme gegen „Gesamtkurswert … EUR“, Seitenüberträge („Übertrag Kurswert“) und „Anzahl Posten“ und bricht bei Widerspruch ab. Das zurückgegebene `DepotSnapshot` setzt `completeness` aber nicht (bleibt unbekannt). V10 sperrt deshalb die Stichtagsübernahme mit `DEPOT_LIST_COMPLETENESS_UNKNOWN` (siehe 4.25).

**Auftrag:** Im ING-Jahresdepotauszug `completeness = COMPLETE` mit der Gesamtkurswertzeile als Fundstelle setzen (analog Baader/Deka), wenn
1. Gesamtkurswert ausgewiesen ist und der exakten Summe der Positionskurswerte entspricht (Beträge sind zweistellig; die heutige Toleranz 0,005 nur beibehalten, wenn das Layout tatsächlich gerundete Einzelwerte ausweist, und das begründen),
2. alle Seitenüberträge stimmen,
3. eine ausgewiesene „Anzahl Posten“ der Positionszahl entspricht; die Postenzeile zusätzlich als Fundstelle anhängen, wenn vorhanden,
4. keine positionsähnliche Zeile unerkannt blieb (Zeile im Positionsbereich, die weder `STATEMENT_ROW` noch ISIN-Folgezeile ist). Sonst `completeness` unbekannt lassen und eine Warnung mit Fundstelle ausgeben, nicht abbrechen.

Keine weitere Semantik: kein Buchungsereignis, keine Bewertung als Bestandsbewegung, Stichtag unverändert aus „zum … abgeschlossene Aufstellung“. Kein V10-Code.

**Prüfung/Abnahme:** synthetische ING-Auszüge: einseitig vollständig (→ `COMPLETE`), mehrseitig mit Übertrag (→ `COMPLETE`), mit und ohne „Anzahl Posten“, unerkannte Positionszeile (→ unbekannt + Warnung), Summenabweichung (bestehender Abbruch oder unbekannt, Verhalten dokumentieren); Fundstelle der Vollständigkeit vorhanden; JSON-Rundlauf. Regression comdirect/Baader/Deka-Snapshots. Lokaler ING-Korpus: Zahl der `jahresdepotauszug`-Dokumente mit `COMPLETE`/unbekannt nur als Kennzahl melden; Originale nicht ins Repository.

**V10-Folge (nach Parser-Release und Pin):** V10-161 gibt `("user.ing-wertpapiere", "jahresdepotauszug")` für die Stichtagsübernahme frei.

**Stand Parser 0.12.2 (15. November 2026):** umgesetzt wie beschrieben; Toleranz 0,005 bleibt nur für den bestehenden Abbruch, `COMPLETE` verlangt exakte Gleichheit. Unerkannte Zeilen „<Zahl> Stück …“ ergeben Warnung `ING_POSITIONSZEILE_UNERKANNT`. Lokaler Korpus 6/6 `COMPLETE`. V10-161 freigegeben (lokaler Pin).

### 4.29 Depotpositionen: zusätzlich belegte WKN (umgesetzt in Parser 0.13.0, 15. November 2026)

**Befund (Nutzerbefund V10-162):** `DepotPosition` trug nur eine Kennung (`security_id`). ING-Jahresdepotauszug und Baader-Depotaufstellungen nennen ISIN und WKN; die WKN wurde verworfen, V10 konnte sie weder zur Zuordnung nutzen noch beim Anlegen vorschlagen.

**Umsetzung:** `DepotPosition.security_wkn` (optional, sechsstellig, Pflichtfundstelle; Widerspruch zu einer WKN-`security_id` wird abgewiesen). ING und Baader befüllen das Feld aus der Positionszeile. comdirect-Finanzreports nennen je Position nur eine Kennung; Deka/FNZ keine WKN – dort bleibt es unbekannt. Schema `1.17.0` (1.16.0 → `security_wkn` unbekannt), API `0.15`. Lokaler Korpus (nur Kennzahlen): ING 113, Baader 158 Positionen mit belegter WKN.

### 4.30 ING-Girokontoauszug: tatsächliche Kontobuchungen (umgesetzt in Parser 0.14.0, 15. November 2026)

**Befund (V10-164, Nutzerentscheidung 15. November 2026):** ING-Abrechnungen liefern ihre Geldbewegung als `EXPECTED`; eine tatsächliche Kontobuchung belegt nur der Girokontoauszug des Verrechnungskontos. Diesen erkannte der Parser nicht.

**Umsetzung:** Handler `user.ing-wertpapiere`/`girokontoauszug` (Erkennung: „Girokonto Nummer …“, „Kontoauszug <Monat> <Jahr>“, „Neuer Saldo“). Konto mit IBAN und Kontonummer (Typ GIRO), Anfangssaldo (Stichtag unbekannt) und Endsaldo zum Auszugsdatum; Saldoabgleich über den gemeinsamen Kern (`BALANCE_MISMATCH`). Jede Buchungszeile „TT.MM.JJJJ <Art/Text> <Betrag>“ ergibt ein `CASH_BOOKING` mit `ACTUAL`, Buchungstag, Valuta aus der stets folgenden Valutazeile (auch wenn diese mit einer Zahl endet) und vollständigem Buchungstext. Wertpapierbuchungen: ISIN und „WP-ABRECHNUNG <Nr>“ als `RECOGNIZED`-Referenz; die Nummer steht nicht in der ING-Abrechnung (dort nur die Ordernummer). Ein Fußnotenzeichen am Betrag wird nur abgetrennt, wenn der Auszug die Fußnote erklärt; sonst Abbruch. Datumszeile ohne Betrag → `ING_BUCHUNGSZEILE_UNERKANNT`. Gegenpartei wird nicht abgeleitet.

**Prüfung:** 6 synthetische Fälle; lokaler Korpus (nur Kennzahlen): 5 Auszüge, 742 Buchungen, alle Salden abgestimmt, 21 Wertpapierbuchungen mit Referenz; übrige ING-Erkennung unverändert.

### 4.31 FNZ-Depotauszug: Stichtag und Vollständigkeit belegen (Parser 0.35.0 und V10-Freigabe umgesetzt)

**Befund (V10-166):** `depotauszug` verlangt einen expliziten Belegstichtag; Positionen werden nur bei vollständiger Erkennung und passender Gesamtsumme als `COMPLETE` markiert. Der Bestandsabschnitt einer Umsatzabrechnung erzeugt keinen Snapshot. Parser 0.35.0 (API 0.17, Schema 1.23.0) wurde lokal gebaut und in V10 installiert; `REPORT_SNAPSHOT_HANDLERS` gibt den Handler frei. Gezielte Parser- und V10-Workflowtests bestanden.

**Auftrag:**
1. Stichtag aus der Beleg-Kopfzeile (Depotauszug „per/zum …“ bzw. Abrechnungsdatum) mit Fundstelle; Kursdatum bleibt `price_date`. Ohne belegten Stichtag kein Snapshot.
2. `completeness = COMPLETE` mit Fundstelle der Gesamtwertzeile nur, wenn Gesamtwert ausgewiesen, exakt gleich Positionssumme und keine positionsähnliche Zeile im Bestandsabschnitt unerkannt blieb (Warnung mit Fundstelle). Bei Abweichung `completeness` unbekannt.
3. Klären und dokumentieren, ob der Bestandsabschnitt einer Umsatzabrechnung den gesamten Depotbestand oder nur die betroffenen Fonds zeigt; nur im ersten Fall `COMPLETE`.

**Prüfung/Abnahme:** synthetische Fälle (vollständig, Summenabweichung, ohne Gesamtwert, unerkannte Zeile, vertikales Layout, Umsatzabrechnung mit Teilbestand); JSON-Rundlauf; lokaler Korpus nur Kennzahlen (`COMPLETE`/unbekannt je Handler). Kein V10-Code.

**V10-Folge:** V10-166 gibt die belegten Handler in `REPORT_SNAPSHOT_HANDLERS` frei.

### 4.32 Bank of Scotland: Tages- und Festgeldauszüge vollständig und saldenstimmig (Parser umgesetzt, 27. November 2026)

**Befund (V10-167, lokaler Korpus mit 75 PDFs, nur Kennzahlen):** 30 Kontoauszüge, 45 andere Dokumentarten. Mehrzeilige Buchungszeilen werden zusammengesetzt; Auszüge ohne Buchungen sind bei übereinstimmenden Salden gültig. Buchungsvorzeichen werden anhand der Textsemantik und, wenn nötig, der gedruckten Gesamtsumme aufgelöst; ungeklärte Zeilen bleiben Fehler. Alle 30 Kontoauszüge parsebar und saldenstimmig, 0 offene Parserissues. BoS-Unit-Tests: 20 bestanden. Die übrigen Dokumentarten bleiben außerhalb dieses Kontoauszughandlers.

**Auftrag:**
1. Ursache jedes `BALANCE_MISMATCH` klären (fehlende oder doppelt gezählte Zeilen, Vorzeichen, Zins-/Steuerzeilen); Saldo Anfang + Buchungen = Saldo Ende exakt.
2. Festgeldauszug ohne Bewegung als gültigen Auszug mit Anfangs- und Endsaldo liefern statt abzubrechen; Anlage, Zinsgutschrift, Steuer und Rückzahlung bei Fälligkeit als `ACTUAL`-Buchungen.
3. Konto mit IBAN (wo im Beleg vorhanden) und Typ TAGESGELD/FESTGELD; Festgeld mit Laufzeit/Zinssatz nur, wenn belegt.
4. Jahressteuerbescheinigung als Steuerinformation (analog vorhandener Steuerbescheinigungen); Eröffnung/Schließung/Zinsänderung/Einlagensicherung nur als erkannte Information ohne Buchung.

**Prüfung/Abnahme:** synthetische Fälle je Layout; lokaler Korpus: alle Auszüge saldenstimmig oder mit begründeter Warnung, Kennzahlen je Belegart. Kein V10-Code.

### 4.33 pbb direkt: Modul freigeben (Parser und V10-Adapter umgesetzt, 27. November 2026)

**Befund (V10-169):** Das Legacy-Modul `pbb_direkt` war mangels geprüfter Implementierung gesperrt. Das neue Plugin `user.pbb-direkt` erkennt alle 24 lokalen PDFs. Parser und V10-Adapterprobe erkennen 24/24 ohne Parserissues; der Legacy-Sperreintrag bleibt bestehen.

**Umsetzung:** Kontoauszüge liefern Kontoidentität, Anfangs-/Endsaldo und `ACTUAL`-Bewegungen mit rechnerischem Saldoabgleich. Rechnungsabschlüsse, Steuerbescheinigungen, Steuerreport, Steueroptimierung und Einlagensicherungsunterlagen bleiben Informationen; Steuern werden nicht als zusätzliche Geldbewegung gebucht. V10-Vorschau und JSON-Codec bewahren Bewegungen, Salden, Steuerwerte und zugehörige Belege. Ohne eindeutige Zielkontozuordnung bleiben Buchungen `needs_review`.

### 4.34 FNZ/finvesto: Umsatzabrechnung buchungsfähig, Konto-flex-Auszug, Entgelte (Parser 0.15.0 umgesetzt bis auf 7./8., 16. November 2026)

**Stand Parser 0.15.0:** Punkte 1–6 umgesetzt (Feldnamen `CashMovement.settlement_route`, `FinancialEvent.related_bank_reference`; Schema 1.18.0, API 0.16). Konto-flex-Auszüge mit Buchungszeilen brechen bis zu einem echten Beleg ab. Punkt 7 nur synthetisch (Zielkonto bleibt unbekannt), Punkt 8 offen. Korpus: 8 Umsatzabrechnungen, 3 Konto-flex-Auszüge, 14 Referenzen, 3 verknüpfte Paare, keine Issues. ParserSuite 456 bestanden, Ruff sauber; Wheel-SHA-256 `4a95f944de3c512f6c3ee17357b3772a5bdc3fdcbb4fba2f483497f0b6927f7d`.

**Befund (V10-170, Parser 0.14.1, Webprofil 11 FNZ-Belege, nur Kennzahlen):** 8 Umsatzabrechnungen erkannt mit 8 Käufen (je ‹Betrag› „Zahlungsbetrag aus Überweisung“, vermögenswirksame Leistungen), 3 Ausschüttungen mit sofortiger Wiederanlage, kein Verkauf. 3 Kontoauszüge „finvesto Konto flex“ (Saldo ‹Betrag›, ohne Buchungen) werden nicht erkannt. Kein Beleg zum Depotführungsentgelt im Profil. V10 sperrt alle Umsätze mit:

- `BANK_REFERENCE_MISSING`, obwohl jeder Umsatz „Ref. Nr. …/…, Buchungsdatum …“ trägt; der Parser liest die Referenz nur für die `event_id`.
- Geldbewegung ohne Konto und nur `EXPECTED`: Beim Kauf zahlt der Arbeitgeber per Überweisung direkt an FNZ (kein Kundenkonto berührt); bei Ausschüttung + Wiederanlage fließt kein Geld.
- Ausschüttung und Wiederanlage verweisen im Beleg aufeinander („Wiederanlage des Zahlungsbetrags erfolgt in Depotposition … mit Ref. Nr. X“ / „Wiederanlage Fondsertrag erfolgt aus Depotposition … mit Ref. Nr. Y“), strukturiert fehlt der Bezug.
- Entgelttabelle „Entgelte | Betrag | offene Forderung | belasteter Betrag“: der Parser nimmt nur die erste Zahl; offene Forderung und belasteter Betrag werden nicht unterschieden.
- „gezahlte Devisenkursmarge … (im Devisenkurs enthalten)“ ist kein zusätzlicher Abzug, wird aber nicht ausgewiesen.

**Nutzerentscheidungen (16. November 2026), Grundlage für V10, nicht für Parserlogik:** VL-Kauf nur als Stückzugang ohne V10-Geldkonto; Ausschüttung mit Wiederanlage als ein Vorgang ohne Geldkonto; Verkaufserlös wird dem finvesto Konto flex gutgeschrieben.

**Auftrag:**

1. `bank_reference` = „Ref. Nr.“ des Umsatzes mit Fundstelle, `bank_reference_status = RECOGNIZED`; doppelte Referenz im Beleg bleibt Abbruch wie bisher.
2. Finanzierungsweg der Geldbewegung belegt ausweisen (kleine API-Erweiterung, Feldname im Parser festlegen): „Zahlungsbetrag aus Überweisung“ → externe Einzahlung, kein Kundenkonto; „Wiederanlage …“ → Wiederanlage; sonst unbekannt. Hinweis „vermögenswirksame Leistungen“ als `purpose` mit Fundstelle. Zahlungsstatus bleibt `EXPECTED`.
3. Ausschüttung ↔ Wiederanlage: Gegenreferenz („mit Ref. Nr.“) strukturiert mit Fundstelle an beiden Ereignissen; Abbruch oder Fehler-Issue, wenn Gegenreferenz fehlt, auf kein Ereignis im Beleg zeigt oder Zahlungsbeträge/Währung abweichen.
4. Entgelttabelle: je Zeile Betrag, offene Forderung, belasteter Betrag; Betrag = offen + belastet exakt, sonst Fehler-Issue. Nur der belastete Betrag ist `INCLUDED_IN_SETTLEMENT`; offene Forderung > 0 als eigener Gebühreneintrag `INFORMATIONAL` plus Warnung (später belastet, nicht erraten wie).
5. Devisenkursmarge als `INFORMATIONAL`-Kostenangabe mit Mittelkurs und Fundstelle; nie vom Zahlungsbetrag abziehen.
6. Neuer Handler „finvesto Konto flex“-Kontoauszug: IBAN, Zeitraum, Kontostand alt/neu, `ACTUAL`-Buchungen mit Belegnummer als Referenz, Saldoabgleich; Auszug ohne Buchungen ist gültig (kein Abbruch).
7. Verkauf: Zielkonto der Gutschrift nur, wenn im Beleg genannt (IBAN/Kontonummer mit Fundstelle); sonst unbekannt. Kein Korpusbeleg – nur synthetisch prüfen und als ungeprüft am echten Layout kennzeichnen.
8. Depotführungs-/Jahresentgelt: kein Beleg vorhanden; erst mit Nutzerbeispiel umsetzen.

**Prüfung/Abnahme:** synthetische Fälle (VL-Kauf mit Entgelt, zwei Käufe in einem Beleg, Ausschüttung + Wiederanlage USD, Gegenreferenz fehlt/abweichender Betrag, offene Entgeltforderung > 0, Summenfehler Entgelttabelle, Konto-flex-Auszug leer und mit Buchungen, Verkauf mit/ohne Zielkonto); JSON-Rundlauf; lokaler Korpus nur Kennzahlen (Referenz erkannt, Paare verknüpft, Konto-flex erkannt). Kein V10-Code.

**Nachtrag 27. November 2026 / Wiedervorlage:** Konto-flex-Auszüge mit Buchungen sind nun anhand zweier echter FNZ-Belege umgesetzt (Parser 0.35.3), einschließlich Saldoabgleich und verlustfreier V10-Vorschau. Die acht älteren Umsatzabrechnungen, ein Verkauf mit benanntem Zielkonto und ein Depotführungs-/Jahresentgelt bleiben bis zu eindeutigen Beleglayouts zurückgestellt.

**V10-Folge:** V10-170 gibt FNZ-Kauf, Ausschüttung+Wiederanlage und Verkauf nach den Nutzerentscheidungen frei (Buchungslogik, unabhängige Prüfung vor Merge).

### 4.35 ING-Depotübersicht als CSV-Export (Parser 0.16.0 umgesetzt, 18. November 2026)

**Anlass (V10-183):** Nutzer hat ING-Webbanking-Exporte „Depotbewertung/Depotübersicht vom TT.MM.JJJJ HH:MM“ (CSV, UTF-8 mit BOM) als Bestandshistorie. Aufbau: Zeile 1 Titel mit Datum, Zeile 4 `Depotnummer,<Nummer>`, Zeile 6 Kopf mit 17 Spalten (ISIN, Wertpapiername, Stück/Nominale, Einheitskennzeichen, Einstandskurs, Währung, Einstandswert, Währung, Bewertungskurs, Währung, Zeit, Handelsplatz, Kurswert, Währung, Gewinn/Verlust, Währung, Gewinn/Verlust (%)), danach Positionen und `Depot-Gesamtwert` (Einstands- und Kurswertsumme).

**Umgesetzt:**

1. `portman_parsers.extraction.extract_csv(path)`: UTF-8 (BOM optional) als einseitiges Textdokument (`extraction_method = "csv_text"`), Zeilenenden LF; nicht UTF-8 → `CsvExtractionError`. Keine Spaltenlogik in der Extraktion.
2. Handler `user.ing-wertpapiere`/`depotuebersicht` („ING Depotübersicht (CSV)“), Erkennung über CSV-Kopfzeile und Depotnummer. Je Position: ISIN, Name, Stück, Einstandswert, Kurs, Kursdatum, Kurswert, G/V mit Währungen; Fundstelle = Originalzeile. Kursdatum aus „Zeit“: Uhrzeit → Exportdatum, ISO- oder deutsches Datum → dieses Datum, sonst (z. B. Tabellenkalkulations-Seriennummer) unbekannt. Kundenzeile wird nicht gelesen.
3. Vollständig (`COMPLETE`, Fundstelle Gesamtwertzeile) nur bei genau einer Gesamtwertzeile, Kurswertsumme = Gesamtwert exakt, Einstandssumme = Gesamt-Einstand, gleicher Währung und ohne unerkannte Zeile. Sonst unbekannt mit `ING_CSV_SUMME_ABWEICHEND`, `ING_CSV_ZEILE_UNERKANNT` oder `ING_CSV_GESAMTWERT_FEHLT`.
4. Abweichender Spaltenaufbau (z. B. nachträglich in einer Tabellenkalkulation gespeichert, Namen/Dezimalzahlen über Spalten verteilt) → `ING_CSV_LAYOUT_UNBEKANNT` (Fehler), keine Werte, keine Rekonstruktion. Doppelte ISIN → `ING_CSV_ISIN_DOPPELT` (Fehler), kein Bestand. Verstümmelte Umlaute im Kopf („St³ck“, „Wõhrung“) sind zulässig.

**Prüfung:** `tests/unit/test_ing_depot_csv.py` (synthetisch: vollständig, verstümmelte Umlaute, Seriennummer-Kursdatum, verschobene Spalten, Summenabweichung, unerkannte Zeile, doppelte ISIN, BOM/CRLF, Nicht-UTF-8). Parsersuite 464 bestanden; `test_api_and_schema_are_versioned` im ParserLab-venv nur wegen veralteter Installationsmetadaten (0.10.3) rot, mit installiertem Wheel 0.16.0 grün. Ruff sauber. Lokaler Korpus (nur Kennzahlen): 133 Dateien, 129 vollständig, 2 Summen-/Zeilenabweichung (Vollständigkeit unbekannt), 2 mit verschobenen Spalten abgelehnt. Schema/API unverändert (1.18.0/0.16). Wheel-SHA-256 `257e76db0a3ec58ed553431f68e043f530607175cc7a55a1c203f829c851e824`.

### 4.36 comdirect-Depotübersicht als CSV-Export (Parser 0.17.0 umgesetzt, 18. November 2026)

**Anlass (V10-184):** comdirect-Webbanking-Exporte „DEPOTÜBERSICHT“ 2015–2026 (CSV, UTF-8 mit BOM). Kopfblock (Inhaber, `Datum:`, `Kundennummer: 102 <Stammnummer>`), Summenzeilen `Depotwert`/`Kaufwert`/`Veränderung`/`Beleihungswert`; Spaltenreihenfolge und Zusatzspalten änderten sich mehrfach (13 Kopfvarianten), 2020–2021 deutsches Zahlenformat, ISIN-Spalte erst ab etwa 2016-10.

**Umgesetzt:** Handler `comdirect.finanzreport`/`depotuebersicht` (Modul `plugins/comdirect_depot_csv.py`).

1. Spalten über Kopfnamen (Stück/Nom., WKN, Bezeichnung, Wert in EUR, Kaufwert in EUR Pflicht; Währung, Akt./Aktueller Kurs, ISIN, Datum optional). Zahlenformat je Datei aus der Zeile `Depotwert` (Komma → deutsch mit Tausenderpunkt, sonst Punkt).
2. Depotnummer = Stammnummer aus `Kundennummer` ohne dreistelliges Präfix – wie beim comdirect-Finanzreport ohne Depotnummer.
3. Kennung: gültige ISIN, sonst WKN; bei ISIN zusätzlich `security_wkn`. Kaufwert „--“ = unbekannt (z. B. Bezugsrecht).
4. Vollständig (`COMPLETE`, Fundstellen Depotwert- und Kaufwertzeile) nur bei Kaufwertsumme = `Kaufwert` exakt **und** |Wertsumme − `Depotwert`| ≤ 0,‹Betrag› je Position (comdirect summiert ungerundete Werte; Korpus: Abweichung 0–3 Cent, höchstens 0,0019 je Position). Sonst unbekannt mit `COMDIRECT_CSV_SUMME_ABWEICHEND`/`_ZEILE_UNERKANNT`/`_GESAMTWERT_FEHLT`.
5. Stichtag aus `Datum:` (ISO oder TT.MM.JJJJ); Tabellenkalkulations-Seriennummer → `COMDIRECT_CSV_DATUM_UNBEKANNT` (Fehler, kein Bestand). Fehlende Pflichtspalte → `COMDIRECT_CSV_LAYOUT_UNBEKANNT`; doppelte Kennung → `COMDIRECT_CSV_KENNUNG_DOPPELT`. Kopf-Rest „Zeit“ in Zeile 1 wird ignoriert.

**Prüfung:** `tests/unit/test_comdirect_depot_csv.py` (neuer und alter Aufbau, deutsches Zahlenformat, Rundungsgrenze, Kaufwert exakt, Seriennummer-Datum, Zusatztabelle, Kopf-Rest, fehlende Pflichtspalte). Parsersuite 472 bestanden (Versionstest wie bei 4.35 nur mit installiertem Wheel grün), Ruff sauber. Korpus (nur Kennzahlen): 133 Dateien, 129 vollständig, 1 unbelegt (handschriftliche Zusatztabelle), 3 abgelehnt (Seriennummer-Datum). Wheel-SHA-256 `11291067aacf46972523f59c933c1a28effbad2248fa1456e3e33f0d0e78af72`.

### 4.37 comdirect-Finanzreport: Buchungsart je Kontobuchung belegen (Parser 0.18.0 umgesetzt, 19. November 2026)

**Anlass (V10-192 Performance-Berechnungsbrücke, Nutzerentscheidung 19. November 2026):** Die Brücke ordnet Kontobuchungen nur nach belegten Merkmalen zu Kauf/Verkauf, Ertrag, Gebühr oder Steuer; Texterkennung in V10 ist ausgeschlossen. Im Finanzreport (Handler `comdirect.finanzreport`/`finanzreport`, Kontoabschnitte Giro/Verrechnung/Tagesgeld) setzt der Parser `CashMovement.movement_type` bisher nur für Karte, Zinsgutschrift, Übertrag und Entgelte; Kupon-, Ertrags- und Wertpapierzeilen tragen `OTHER`. Messung auf einer Profilkopie (nur Kennzahlen): rund 140 Gutschriften mit Wertpapierbezug ohne Steuermitteilung (Buchungstexte „Kupon …“, „Zins/Dividende“) und rund 580 Wertpapierbelastungen sind dadurch nicht belegt typisiert.

**Auftrag:** Für jede Kontobuchungszeile des Finanzreports `movement_type` aus dem belegten Buchungstext setzen, sonst `OTHER` lassen:

1. Kupon, Ertragsgutschrift, Ausschüttung, Dividende, Zins/Dividende mit Wertpapierbezug → `DIVIDEND_CREDIT`.
2. Wertpapierkauf, Sparplanausführung, Wertpapierbezug (Belastung mit Wertpapierangaben) → `SECURITY_BUY`.
3. Wertpapierverkauf, Wertpapiereinlösung, Fälligkeit (Gutschrift mit Wertpapierangaben) → `SECURITY_SELL`.
4. Kapitalertragsteuer, Solidaritätszuschlag, Kirchensteuer, Vorabpauschale als eigene Belastung → `TAX_DEBIT`; Steuererstattung → `TAX_REFUND`.
5. Sollzinsen → `INTEREST_DEBIT` (Habenzinsen bleiben `INTEREST_CREDIT`); Storno einer Buchung → `REVERSAL`.

**Regeln:** Beträge, Vorzeichen, Datumsfelder, Wertpapierangaben und Referenzen bleiben unverändert. Die Buchungsart stützt sich auf die vorhandene Evidenz der Buchungszeile (`evidence_ids`); fehlt ein eindeutiger Buchungstext, bleibt `OTHER` (kein Raten aus Betrag oder Vorzeichen). Mehrdeutige Texte (z. B. „Wertpapiere“ ohne Richtung) nur zusammen mit belegtem Vorzeichen der Buchungszeile typisieren und in der Prüfung aufführen. Keine echten Kontodaten in Tests.

**Prüfung:** synthetische Finanzreport-Zeilen je Fall 1–5 und je ein `OTHER`-Fall; bestehende Finanzreporttests unverändert grün; Korpus-Kennzahlen vorher/nachher je `movement_type` (nur Anzahlen). Neue Parserversion mit Wheel für den lokalen V10-Pin.

**V10-Folgeaufgabe:** V10-208 speichert die Buchungsart und füllt sie für bereits gespeicherte Belege über die vorhandene Nachauswertung (`start_reparse`).

**Umgesetzt (Parser 0.18.0):** `_finanzreport_booking_type` in `plugins/comdirect.py` für aktuelles und historisches Layout, Punkte 1–5 wie beauftragt; „Wertpapiere“ nach Vorzeichen; Bezeichnungen mit unpassendem Vorzeichen bleiben `OTHER`; historischer „Kontoabschluss“ mit Belastung nicht mehr `INTEREST_CREDIT`. Korpus (226 Finanzreports, nur Anzahlen): `OTHER` 6.302 → 5.456; `SECURITY_BUY` 521, `DIVIDEND_CREDIT` 318, `INTEREST_DEBIT` 7, `REVERSAL` 4, `SECURITY_SELL` 2. Parsersuite 474 bestanden, Ruff sauber; V10-Pin `requirements-parser-local.txt` auf 0.18.0, V10-Suite 893 bestanden, 4 übersprungen. Nicht typisiert (außerhalb des Auftrags): Lastschrift, Kontoführungs-/Auslandsentgelt, Gebühren/Spesen – Folgeauftrag bei Bedarf.

### 4.38 ING-Girokontoauszug: Buchungsart für Entgelt, Gutschrift, Gehalt/Rente, Storno/Retoure und Abschluss (Parser 0.19.0 umgesetzt, 19. November 2026)

**Anlass (V10-192/V10-208, Nutzerauftrag 19. November 2026):** Im Handler `user.ing-wertpapiere`/`girokontoauszug` setzt `GIRO_TYPES` nur Wertpapierkauf/-verkauf, Lastschrift, Dauerauftrag und Überweisung sowie „Zins/Dividende“ mit ISIN. Messung auf einer Profilkopie (nur Anzahlen): 32 „Entgelt“-Belastungen (Visa-Fremdwährungsentgelte) zählen in der Performance-Brücke dadurch als performanceneutral statt als Gebühren; 213 „Gutschrift“, 81 „Gehalt/Rente“, 2 „Storno“, 2 „Retoure“ und 1 „Abschluss“ bleiben `OTHER`.

**Auftrag:** `movement_type` aus der belegten Buchungsart der Buchungszeile (Spalte „Buchung“) plus Vorzeichen:

1. „Entgelt“ → Belastung `FEE_DEBIT`, Gutschrift `FEE_REFUND`.
2. „Gutschrift“, „Gehalt/Rente“ (Gutschrift) → `DEPOSIT`.
3. „Storno“, „Retoure“ → `REVERSAL`.
4. „Abschluss“ → nur wenn der Buchungstext es belegt: Zinsen/Habenzinsen mit Gutschrift → `INTEREST_CREDIT`, Sollzinsen/Zinsen mit Belastung → `INTEREST_DEBIT`, Entgelt/Gebühr mit Belastung → `FEE_DEBIT`; sonst `OTHER`.

**Regeln:** wie 4.37 – Beträge, Daten, Gegenpartei, Verwendungszweck und Wertpapierangaben unverändert; bei unpassendem Vorzeichen `OTHER`; keine echten Kontodaten in Tests.

**Prüfung:** synthetische Kontoauszugszeilen je Fall und je ein `OTHER`-Fall; bestehende ING-Tests grün; Korpus-Kennzahlen vorher/nachher (nur Anzahlen). V10 übernimmt die Werte über die Nachauswertung (V10-208); keine V10-Codeänderung nötig.

**Umgesetzt (Parser 0.19.0):** `_giro_booking_type` in `plugins/ing.py`, Punkte 1–4 wie beauftragt. Korpus (80 ING-Kontoauszüge, nur Anzahlen): `OTHER` 340 → 10 (verbleibend 9 „Wertpapiergutschrift“, 1 „Abschluss“ ohne Text); neu `DEPOSIT` 294, `FEE_DEBIT` 32, `REVERSAL` 4. Parsersuite 475 bestanden, Ruff sauber; V10-Pin auf 0.19.0. Nachtrag Parser 0.19.1 (Nutzerentscheidung 19. November 2026): „Wertpapiergutschrift“ ist bei der ING der Verkaufserlös → Gutschrift `SECURITY_SELL`, Belastung bleibt `OTHER`; Pin 0.19.1.

### 4.39 ING-Ertragsgutschrift (Fondsausschüttung) lesen (Parser 0.20.0 umgesetzt, 19. November 2026)

**Anlass (Nutzerbefund):** Die ING-„Ertragsabrechnung“ mit Titel „Ertragsgutschrift“ wird als `UNSUPPORTED_DOCUMENT` abgelehnt (Profil: 5 benannte und 7 Postbox-Belege), weil `user.ing-wertpapiere` nur „Dividendengutschrift“ erkennt. Die zugehörige Kontoauszugszeile „Zins/Dividende“ bleibt dadurch ohne Abrechnung, Steuer und Teilfreistellung.

**Auftrag:** Titel „Ertragsgutschrift“ über den vorhandenen Handler `dividendengutschrift` lesen (gleicher Aufbau: ISIN (WKN), Wertpapierbezeichnung, Nominale, Ex-Tag, Zahltag, Brutto in Fremdwährung, Devisenkurs, „Gesamtbetrag zu Ihren Gunsten“, Abrechnungs-IBAN, Valuta, Steuerteil mit Teilfreistellung und Sparer-Pauschbetrag). Zusätzlich „Ertragsausschüttung per Stück“ als Satz je Stück und Attribut `income_kind = ertragsausschuettung` mit Fundstelle des Titels. Ereignisart `DIVIDEND`, Buchungsart `DIVIDEND_CREDIT`. V10 braucht keine Änderung (Handler freigegeben).

**Prüfung:** synthetischer Beleg mit Fremdwährung und Steuerteil; bestehende ING-Dividendentests grün; Korpus: Anzahl erkannter Ertragsgutschriften.

**Umgesetzt (Parser 0.20.0):** Erkennung und Attribute wie beauftragt; zusätzlich einbehaltene KapSt/Soli/KiSt der Vorderseite (auch „anteilig“ je Depotinhaber) als Steuerkomponenten – sie fehlten auch bei Dividendengutschriften. Korpus: 11/11 Ertragsgutschriften gelesen; 41 von 170 Dividendengutschriften jetzt mit KapSt. V10-Pin 0.20.0, V10-Suite 912 bestanden. Gegenprobe auf Profilkopie: erneutes Einlesen des Belegs vom ‹Datum› ergänzt die Kontoauszugsbuchung (‹Betrag›), Steuer belegt. **Hinweis:** Bereits abgelehnte Belege erfasst die Nachauswertung nicht (keine Buchung/Belegzuordnung); sie müssen einmal neu eingelesen werden. Die 41 Dividenden mit fehlender KapSt ergänzt die Nachauswertung nur, soweit sie neue Steuerdetails an verknüpften Buchungen nachträgt (prüfen).

### 4.40 ING-Vorabpauschale ohne Belastung und comdirect-Ertragsthesaurierung (19. November 2026)

**Anlass:** 20 ING-„Vorabpauschale“-Mitteilungen werden abgelehnt, weil der Handler `vorabpauschale` „Gesamtbetrag zu Ihren Lasten“ verlangt; bei verrechnetem Sparer-Pauschbetrag steht „Gesamtbetrag zu Ihren Gunsten EUR 0,00“. 19 comdirect-Belege „Gutschrift fälliger Wertpapier-Erträge / Ertragsthesaurierung“ (keine Barausschüttung, Steuer in separater Steuermitteilung) haben keinen Handler.

**Auftrag:** (1) ING: „zu Ihren Gunsten“ mit Betrag 0 bzw. Erstattung als Vorabpauschale ohne Belastung lesen (Steuerinformation mit Vorabpauschale je Stück, Teilfreistellung, steuerpflichtigem Ertrag, verrechnetem Pauschbetrag; Geldbewegung nur bei Betrag ≠ 0). (2) comdirect: Ertragsthesaurierung als saldenneutrales Ertragsereignis ohne Geldbewegung (Bestand, Thesaurierung je Stück, Geschäftsjahr, Zufluss, Referenz der Steuermitteilung).

**Umgesetzt (Parser 0.21.0):** ING „zu Ihren Gunsten/Lasten“, Valuta ersatzweise Zahltag, Satz „per Stück … EUR“ oder nur „Vorabpauschale gem. … EUR x“; bei 0,00 keine Geldbewegung, `ADVANCE_TAX` ohne Komponenten mit steuerpflichtigem Ertrag; negative Korrekturwerte behalten das Vorzeichen. comdirect `ertragsthesaurierung` → `ACCUMULATION_NOTICE` (V10: Information). Korpus: 21 von 21 Vorabpauschalen und 19 von 19 Thesaurierungen gelesen.

### 4.41 ING-Depotauszug per Stichtag als Depotbestand (19. November 2026)

**Anlass:** 21 ING-„Depotauszug per TT.MM.JJJJ“ werden abgelehnt; erkannt wird nur „Jahresdepotauszug“.

**Auftrag:** „Depotauszug per …“ wie `jahresdepotauszug` als Depotbestand lesen (Stück/Nominale, Bezeichnung, ISIN (WKN), Kurs, Kurswert, ggf. Devisenkurs; Stichtag aus dem Titel; Vollständigkeit nur bei belegter Gesamtsumme).

**Umgesetzt (Parser 0.21.0):** `jahresdepotauszug` liest auch „Depotauszug per …“ als `DepotSnapshot`; unbekannte Zeilen lassen die Vollständigkeit offen. Korpus: 21 von 21 gelesen.

### 4.42 Stückeingänge und -ausgänge (ING Übertrag/Umtausch, comdirect Ein-/Ausbuchung) (19. November 2026)

**Anlass:** ING „Übertrag Eingang“, „Umtausch Eingang“ (Bestandsveränderung, 6) und comdirect-Ein-/Ausbuchungsbestätigungen (3) werden abgelehnt.

**Auftrag:** `TRANSFER_IN`/`TRANSFER_OUT` mit Stückbewegung, ISIN/WKN, Schlusstag, Auftrags-/Referenznummer, Gegenbank bzw. Begünstigtem und `transfer_details` wie bei Baader (4.25); „Umtausch“ als Kapitalmaßnahmen-Information (Verhältnis, alte/neue Kennung) ohne eigene Bestandsbuchung. V10-Folge: Freigabe der Handler im Adapter (wie V10-143) und Abgleich mit manuell gebuchten Lieferungen (V10-209).

**Umgesetzt (Parser 0.21.0, V10 19. November 2026):** ING `bestandsveraenderung`: „Übertrag Eingang/Ausgang“ → `TRANSFER_IN/OUT` mit `transfer_details` je Position; „Umtausch …“ und „Wertpapier Eingang“ → `CORPORATE_ACTION_NOTICE` (Nutzerentscheidung: nur Information). comdirect `depotausgang` → `TRANSFER_OUT`. V10 (Nutzerentscheidung „Paaren zu einem Übertrag“): vollständig belegte Seiten werden als Information übernommen und gespeichert (`security_transfer_legs`, Migration 0051); Ausgang und Eingang mit gleicher ISIN und Stückzahl, höchstens 14 Tage Abstand und eindeutig zugeordneten V10-Depots werden zu einem Depotübertrag (V10-209, Tranchen wandern mit, Buchungstag = Ausgang); ein passender manueller Übertrag wird nur verknüpft. Ohne Gegenstück bleibt die Seite offen (Depotseite → Übertragsbelege). Korpus: 14 Bestandsveränderungen und 3 Depotausgänge gelesen.

### 4.43 ING-Ertragsabrechnung: steuerliche Angaben der Rückseite (20. November 2026)

**Anlass:** In der Steuerübersicht bleiben bei ING-Dividenden/Erträgen Grundlage, Freistellung, KapSt und Soli „unbekannt“. Die Vorderseite nennt nur „Weitere steuerliche Informationen … Rückseite“; dort stehen „KapSt-pflichtiger Kapitalertrag“, „Mit Sparer-Pauschbetrag verrechnet“, Sparer-Pauschbetrag vor/nach Ertrag und der Quellensteuer-Verrechnungstopf.

**Auftrag:** `TaxEvent.taxable_amount` aus „KapSt-pflichtiger Kapitalertrag“, `exemption_order_used` (mit Fundstelle) aus „Mit Sparer-Pauschbetrag verrechnet“. Nutzerentscheidung: Ist der Ertrag vollständig mit dem Pauschbetrag verrechnet und weist der Beleg keinen Steuerabzug aus, sind KapSt und Soli belegt 0 (Fundstelle Verrechnungszeile); bei teilweiser Verrechnung ohne Steuerzeile bleibt die Steuer unbekannt. Kirchensteuer nennt der Beleg nicht (V10: Einstellung am Steuerbezug).

**Umgesetzt (Parser 0.22.0):** wie beauftragt. Pauschbetrag vor/nach und Verrechnungstopf werden nicht als Jahresstand geliefert, weil `TaxYearState` alle Felder verlangt und der Beleg nur einen Teil nennt. Korpus (181 ING-Dividendenbelege): 180 mit Grundlage, 136 mit verrechnetem Pauschbetrag, 130 mit belegter Steuer 0, 43 mit ausgewiesenem Steuerabzug.

### 4.44 ING-Ertragsabrechnung: Ertrag brutto in EUR (20. November 2026)

**Anlass:** In der Steuerübersicht „Nach Monaten“ ist „Ertrag brutto“ in jedem Monat unbekannt, weil ING-Erträge diesen Wert nicht liefern (comdirect: „Zu Ihren Gunsten vor Steuern“).

**Auftrag/Umsetzung (Parser 0.23.0):** `TaxEvent.gross_income` = Gesamtbetrag zu Ihren Gunsten + ausgewiesene KapSt/Soli/KiSt (Ertrag in EUR vor deutschen Steuern, nach ausländischer Quellensteuer; gleiche Bedeutung wie comdirect). Nutzer ohne Präferenz; empfohlene Variante umgesetzt. Ohne Gesamtbetrag kein Wert. Korpus: 177 von 181 ING-Dividendenbelegen mit Wert.

### 4.45 comdirect-Finanzreport: Tagesgeldzinsen und Freistellungsverbrauch (20. November 2026)

**Anlass:** Zinsen des Tagesgeldkontos zählen zum comdirect-Steuerbezug, ihr Freistellungsverbrauch bleibt aber unbekannt; comdirect stellt dafür keine Steuermitteilung aus, der Finanzreport nennt nur Steuerabzüge.

**Nutzerentscheidung:** Bei KapSt 0 gilt der Bruttozins als verbrauchter Freistellungsauftrag, auch wenn der Beleg nicht zwischen Freistellungsauftrag und Verlusttopf unterscheidet (abgeleitet; ein späterer kumulierter Jahresstand der Bank hat Vorrang).

**Umgesetzt (Parser 0.24.0):** Abgestimmter Zinsabschluss (Summe der Zinssatzzeilen − Steuern = Abschlussrechnung): Bruttozins als `gross_income` und `taxable_amount` (keine Teilfreistellung bei Zinsen), Steuerjahr und Zuflusstag = Abschlusstag. Ohne Steuerzeile belegt Brutto = Netto, dass nichts einbehalten wurde → KapSt/Soli 0 (comdirect druckt keine Nullzeilen). Bei KapSt 0 `exemption_order_used` = Bruttozins mit Fundstelle Buchung; bei KapSt > 0 bleibt der Verbrauch unbekannt. Korpus (49 Zinsabschlüsse): 23 mit Brutto, davon 13 abgeleiteter Verbrauch, 10 mit KapSt > 0; 26 ältere Abschlüsse 2007–2013 ohne Zinssatz-/Abschlusszeile bleiben ohne Steuerwerte.

### 4.46 ING-Vorabpauschale: Freistellungsverbrauch (20. November 2026)

**Anlass:** ING meldet ‹Betrag› verbrauchten Freistellungsauftrag 2026, V10 ‹Betrag›. ‹Betrag› stammen aus ING-Vorabpauschalen, die V10 weder als Steuerinformation speichert noch deren Verrechnung mit dem Sparer-Pauschbetrag kennt (Rest: zwei Dividendenbelege ohne zugeordnete Buchung).

**Umgesetzt (Parser 0.25.0):** `vorabpauschale` liefert `taxable_amount`, `exemption_order_used` aus „Mit Sparer-Pauschbetrag verrechnet“ (Vorzeichen umgekehrt; Korrekturmitteilung gibt Pauschbetrag zurück), Steuerjahr und Zufluss = Zahltag/Valuta. V10: ING-Vorabpauschalen sind Steuerinformation am Instrument (wie comdirect, V10-123); die Nachauswertung legt fehlende Einträge für bereits übernommene Belege an. Der Freistellungsverbrauch wird für Konten mit Steuerbezug gespeichert. Nachträge 0.25.1/0.25.2: Vorabpauschale 0,00 ohne Verrechnungszeile → Verbrauch belegt 0; ING-Dividende Zufluss = Valuta (sonst bleibt der Verbrauch zeitlich nicht einzuordnen). Profilkopie: ING 2026 = ‹Betrag› (Bankwert).

### 4.47 ING-Ertragsabrechnung: anrechenbare ausländische Quellensteuer (20. November 2026)

**Anlass:** Die ING-Steueransicht 2026 nennt ‹Betrag›; das ist die anrechenbare ausländische Quellensteuer der Rückseiten (nicht abgeführte KapSt). V10 kannte nur die einbehaltene Quellensteuer der Vorderseite.

**Umgesetzt (Parser 0.26.0, Schema 1.19.0):** neues optionales Feld `TaxEvent.creditable_foreign_tax` mit Fundstelle (ältere Ergebnisse: unbekannt); ING `dividendengutschrift` liest „Anrechenbare ausländische Quellensteuer“. V10 übernimmt es als Steuerdetail (keine Zahlung) und zeigt es in der Steuerübersicht als „Anrechenbare ausländische Quellensteuer“; die Nachauswertung ergänzt es an vorhandenen Buchungen.

### 4.48 ING- und Baader-Vorabpauschale: Aufschlüsselung (Parser 0.34.0 umgesetzt; V10-Folgeprüfung offen)

**Anlass:** V10-219 (Rückrechnung der Vorabpauschale, [Vorabpauschale.md](Vorabpauschale.md)) braucht die Aufschlüsselung der Belege. comdirect liefert sie; ING `vorabpauschale` liefert nur `taxable_amount` und `exemption_order_used`, Baader `vorabpauschale` nur Steuerbeträge, Bemessungsgrundlage und Zahltag.

**Auftrag:** Soweit im Beleg ausgewiesen und je Feld mit Fundstelle: `advance_before_partial_exemption` („Vorabpauschale gem. § 18 InvStG“), Teilfreistellungsbetrag und `partial_exemption_rate` (z. B. „abzgl. Teilfreistellungsbetrag 30,00 %“), Freistellungsstand vor und nach Ertrag als Quellenstand (ING „Sparer-Pauschbetrag vor/nach Ertrag“; Baader „Steuertöpfe vorher/nachher“, soweit vollständig). Nicht ausgewiesene Werte bleiben unbekannt; keine Berechnung im Parser.

**Prüfung/Abnahme:** synthetische Fälle je Bank mit und ohne Teilfreistellung, Freistellung verrechnet/teilweise/Steuerabzug, Korrekturmitteilung; Korpusvergleich ohne Verschlechterung; exakte Dezimalwerte und JSON-Rundlauf.

**Parserstatus:** umgesetzt in Parser 0.34.0/0.35.3: ING „Vorabpauschale gem. § 18 InvStG“ und Teilfreistellungssatz; Baader Betrag vor Teilfreistellung nur bei einer einzelnen eindeutig belegten Zeile. Der lokale V10-Pin ist auf 0.35.3 aktualisiert. **Wiedervorlage (V10-222):** Korpusvergleich und gezieltes Neueinlesen der betroffenen ING-/Baader-Belege im Nutzerprofil; Baader gemeinsam mit V10-142 abnehmen.

### 4.49 FNZ: Vorabpauschale aus Steuerbescheinigung und Online-Auszug (Parser teilweise umgesetzt in 0.35.3)

**Anlass:** FNZ stellt keine eigene Vorabpauschalen-Mitteilung aus (Textsuche in 151 eindeutigen FNZ-PDFs, [Vorabpauschale.md](Vorabpauschale.md)). Belegt ist sie nur im Jahreswert der „Steuerbescheinigung / Steuerliche Information“ je Depotposition und im Online-Auszug als „Verkauf wegen Vorabpauschale“ mit Steuerbelastung aus der Depotposition. Beide Dokumenttypen haben keinen Handler (V10-136).

**Parser umgesetzt:** Handler `fnz.finvesto/vorabpauschale` liest das Steuerjahr aus dem ausgewiesenen Erträgniszeitraum, jede belegte Depotposition/ISIN sowie den Vorabpauschalenbetrag als `advance_before_partial_exemption`; Wert, Steuerjahr und Position haben Fundstellen. Die globale Jahressumme wird nicht als zusätzliche Position ausgegeben. In den bereitgestellten Archiven wurden zwei eindeutige Steuerbescheinigungen mit positiver, positioneller Vorabpauschale gefunden; beide geparst, zusammen zwei Positionsevents, keine Parserfehler. Synthetischer 0-/Positivfall und JSON-Vertrag laufen über die ParserSuite.

**Wiedervorlage:** Im Ordner wurde kein Online-Auszug mit „Verkauf wegen Vorabpauschale“ gefunden. Daher gibt es noch keinen Handler für den tatsächlichen Stückabgang samt zugehöriger Steuerbelastung. Erst ein passendes Beleglayout ermöglicht eine sichere Umsetzung. Im Steuerbescheinigungs-Layout sind weitere je Position ausgewiesene Steuerkomponenten nicht Teil dieses Parserinkrements.

**Prüfung/Abnahme:** synthetische Fälle für Vorabpauschale 0,00 und > 0, Verkauf wegen Vorabpauschale, fehlende Depotposition; keine echten Depotnummern in Tests.

### 4.50 ING-Abrechnung Gemeinschaftsdepot: anteilige Steuern (umgesetzt in 0.26.1, 23. November 2026)

**Anlass:** Nutzerbefund ING-Verkauf ‹Wertpapier› ‹Datum›: Der Beleg weist „KapSt anteilig 50,00 % …“ und den Solidaritätszuschlag je Inhaber zweimal aus. Parser 0.26.0 erkannte nur „Kapitalertragsteuer“ und je Steuerart den ersten Treffer; der Rest der Differenz Kurswert − Endbetrag landete als „Provision“ (‹Betrag› statt ‹Betrag›).

**Umgesetzt:** `ing.py` `_taxes` liest Steuerzeilen zeilenweise (KapSt/Kapitalertragsteuer, Soli, KiSt); jede Zeile ist ein eigener Abzug. Gilt für Kauf/Verkauf, Vorabpauschale und Steuerverrechnung.

**Prüfung:** synthetischer Gemeinschaftsdepot-Verkauf; Korpusvergleich 0.26.0 → Quelle über 702 ING-Belege: genau 2 Verkäufe geändert (Gebühr = belegte Provision, KapSt/Soli je zweimal), Parse-Fehler unverändert 38.

**V10-Folge:** Die Nachauswertung ergänzt nur fehlende Werte und würde die abgeleitete Gebühr stehen lassen (Steuer doppelt). Die zwei gebuchten Verkäufe brauchen eine gezielte Neuübernahme je Beleg (offen).

### 4.51 comdirect-Finanzreport 2009: Lastschrift-ID ist keine Buchungsreferenz (umgesetzt in 0.26.2, 23. November 2026)

**Anlass:** Neuaufbau Beleg für Beleg: Finanzreport ‹Datum› – zwei Lastschriften tragen „ID <Nummer> / <Nummer>“, dieselbe Kennung wie im Februar. Der Parser las sie als `bank_reference` (Muster „Ziffern/Ziffern“); die Übernahme brach an der Eindeutigkeit je Kontokontext ab.

**Umgesetzt:** Beide historischen Lesewege (`_parse_legacy_finanzreport`, Typ-zuerst-Layout) werten „ID … / …“ nicht mehr als Referenz; die Zeile bleibt Verwendungszweck.

**Prüfung:** synthetischer Fall; Korpusvergleich 0.26.1 → 0.26.2 über 1.430 comdirect-Belege: genau 4 Lastschriften (Februar/März 2009) geändert, keine neuen Fehler.

**V10 (unabhängig davon):** Liegt dieselbe Reportreferenz bereits an einem anderen Buchungstag im Kontokontext (früherer Import), speichert der Commit die neue Buchung mit Referenz als Text, aber ohne Kontext, und dem Hinweis „mehrfach vergeben“ – statt mit Datenbankfehler abzubrechen (`SQLiteStore.commit_import`, Test `test_recurring_report_reference_in_separate_imports_does_not_break_commit`).

### 4.52 ING-Depotauszug: Position „Kurs fehlt“ (umgesetzt in 0.26.3, 23. November 2026)

**Anlass:** Neuaufbau, Depotauszug per ‹Datum›: Bezugsrechte stehen mit „Kurs fehlt“ ohne Kurs und Kurswert in der Liste; die Zeile galt als unerkannt, die Vollständigkeit blieb unbelegt.

**Umgesetzt:** Die Zeile ist eine Position mit belegter Stückzahl; Kurs, Kurswert, Währung und Kursdatum bleiben unbekannt (nicht 0). Vollständig, wenn die bekannten Kurswerte den Gesamtkurswert ergeben und die belegte „Anzahl Posten“ passt; ohne Postenanzahl unbelegt.

### 4.53 ING-Bestandsveränderung: Bezugsrechte (umgesetzt in 0.26.3, 23. November 2026; Nutzerentscheidung „Auszug + Ein-/Ausgang“)

**Umgesetzt:** „Wertpapier Eingang“ mit Gattung „…Bezugsrechte“ und dem Satz zur Einbuchung für die laufende Kapitalerhöhung → `RIGHTS_ALLOCATION` (Stückbewegung +); „Wertpapier Ausgang“ mit „…Bezugsrechte“ und dem Satz zur wertlosen Ausbuchung → `RIGHTS_EXPIRY` (Stückbewegung −). Keine Geldbewegung.

**V10:** Beide Arten buchen als reine Stückposition im Depot (`V10_BOOKING_HANDLER_KINDS`, Store-Freigaben, Referenzkontext Depot + ISIN, Instrumentanlage bei der Einbuchung); keine Tranche (Anschaffungskosten unbelegt, bleiben unbekannt), kein Verkauf, kein realisiertes Ergebnis. Test `tests/test_subscription_rights_import.py`.

### 4.54 ING-Bestandsveränderung: Aktiensplit und Spin-off (umgesetzt in 0.27.0, Schema 1.20.0, 23. November 2026; Nutzerentscheidung „Parser + Automatik“)

**Parser:** `FinancialEvent.corporate_action_details` mit Verhältnis „Bestand : Einbuchung“, Bestandsstichtag (Split) bzw. Quell-WKN (Spin-off), jeweils mit Fundstelle; Vorgangsarten `STOCK_SPLIT`/`SPIN_OFF` mit genau einer positiven Stückbewegung (eingebuchte Stücke).

**V10:** Der Beleg ist Information; die Übernahme speichert die Angaben atomar (`document_corporate_actions`, Migration 0057). Danach bucht `document_actions.apply_document_actions` einen Split als Kapitalmaßnahme über den bekannten Bestand (`apply_corporate_action`, Herkunft = Beleg), nur wenn Depot und Wertpapier eindeutig sind, der Bestand am Stichtag bekannt ist (ohne Report/Eröffnung: unbekannt), Bestand × Einbuchung ÷ Bestandsanteil exakt der eingebuchten Stückzahl entspricht und der Bestand bis zum Schlusstag unverändert bleibt. Vorhandene Tranchen werden im Verhältnis aufgeteilt (Kosten bleiben); Stücke ohne Tranche bleiben ohne Einstand. Sonst bleibt der Eintrag mit Grund offen. Spin-offs (Nutzerentscheidung 24. November 2026 „Ja, so buchen“) bucht derselbe Schritt über den bekannten Bestand des Quellwertpapiers am Schlusstag (Quelle über die belegte WKN: WKN-Kennung, sonst deutsche ISIN aus der WKN), wenn Bestand × Einbuchung ÷ Bestandsanteil exakt die eingebuchte Stückzahl ergibt. Das Quellwertpapier bleibt unverändert; die neuen Stücke bleiben ohne Einstand, weil der Beleg die Kostenaufteilung nicht beziffert. Hat das Quellwertpapier Tranchen mit Einstand, bleibt der Eintrag offen (Kostenanteil je Tranche manuell erfassen). Rücknahme des Imports entfernt die daraus gebuchte Maßnahme (Sperre bei späterer Verwendung wie bei manuellen Maßnahmen); manuell zurücknehmbar ist sie nicht. Test `tests/test_document_corporate_actions.py`.

### 4.56 ING-Extra-Konto-Jahresauszug (umgesetzt in 0.28.0, 24. November 2026; Nutzerentscheidung „Jetzt Parser 4.56“)

**Parser:** Der Handler `girokontoauszug` liest auch „Extra-Konto Nummer …“ mit „Kontoauszug JJJJ“ (Kontotyp `TAGESGELD`, Kontoname „Extra-Konto“). Die Zinsabschlusstabelle nach „Abschluss für Konto …“ zählt nicht als Buchung. Neue Buchungsarten: „Lastschrift-Einzug“ (Gutschrift) → `DEPOSIT`, „Zinsertrag“ → `INTEREST_CREDIT`, Kapitalertragsteuer/Solidaritätszuschlag/Kirchensteuer → `TAX_DEBIT`/`TAX_REFUND`.

**V10:** Keine Codeänderung; die Buchungen laufen über den vorhandenen Giro-Handler auf das per IBAN zugeordnete Geldkonto.

### 4.57 comdirect-Steuermitteilung „Änderung Freistellungsauftrag“ (umgesetzt in 0.29.0, 24. November 2026; Nutzerentscheidung „Parser jetzt“)

**Parser:** Handler `freistellungsauftrag_aenderung`; `TAX_NOTICE` ohne Geldbewegung, Steuerart `TAX_REFUND` bei „erstattete Steuern“, `actually_withheld_tax` negativ, in Anspruch genommener Freistellungsauftrag und Jahresstand wie bei den übrigen Steuermitteilungen.

**V10:** Information mit Steuerdetails (Test `test_exemption_order_change_notice_is_tax_information_without_cash_4_57`); die Gutschrift selbst kommt aus dem Finanzreport.

### 4.58 comdirect-Steuermitteilung „Geschäftsvorgang Nr. …“ (umgesetzt in 0.30.0, 24. November 2026; Nutzerentscheidung „Parser jetzt“)

**Parser:** Handler `geschaeftsvorgang_steuer` für die Steuermitteilung zu einer Neuabrechnung (z. B. Dividende nach Storno), gelesen wie die übrigen Steuermitteilungen.

**V10:** Keine Codeänderung; Zuordnung als Steuerdetail zur Ertragsbuchung desselben Wertpapiers wie bei den übrigen (nicht verkaufsbezogenen) Steuermitteilungen.

### 4.59 ING-Umtausch (Ein-/Ausgang) automatisch buchen (umgesetzt in 0.31.0, Schema 1.21.0, 24. November 2026; Nutzerentscheidung „Automatisch buchen“)

**Parser:** „Umtausch Ausgang“ mit „… im Verhältnis a:b in die WKN XXXXXX umgetauscht“ → `EXCHANGE_OUT` (Stückbewegung negativ, `CorporateActionDetails` Art `EXCHANGE`, Verhältnis, neues `target_security_wkn`); „Umtausch Eingang“ mit „Ihre Aktien der WKN XXXXXX wurden im Verhältnis a:b umgetauscht“ → `EXCHANGE_IN` (Stückbewegung positiv, `source_security_wkn`). Ohne belegtes Verhältnis bleibt es `CORPORATE_ACTION_NOTICE`. Nur ein Umtausch darf eine negative Stückbewegung tragen.

**V10:** Migration 0058 (Arten `EXCHANGE_IN`/`EXCHANGE_OUT`, Spalten `security_wkn`, `target_wkn`, `paired_record_id`). `document_actions` paart Aus- und Eingang eindeutig (Bank, Depot, Schlusstag, WKN über Kreuz), verlangt, dass beide belegten Verhältnisse exakt zu den Stückzahlen passen und der Bestand des alten Wertpapiers am Schlusstag bekannt ist und der ausgebuchten Stückzahl entspricht, und bucht dann eine Kapitalmaßnahme „Umtausch“ (Tranchen mit Einstand gehen über, sonst ohne Einstand). Sonst bleibt der Eintrag mit Grund offen („Gegenbeleg fehlt noch“, „Verhältnis … passt nicht“). Rücknahme eines der beiden Importe entfernt die Maßnahme; der andere Beleg wird wieder offen. Tests in `tests/test_document_corporate_actions.py`.

### 4.60 Baader-Kontoauszug des Verrechnungskontos (umgesetzt in 0.32.0, 24. November 2026; Nutzerauftrag „Parser jetzt“)

**Parser:** Handler `periodenkontoauszug` und `tageskontoauszug` (`baader.pdf`): jede Buchung `CASH_BOOKING` mit tatsächlicher Geldbewegung, Buchungstag, Valuta, Buchungsart, ISIN und Vorgangs-Nr.; Anfangs-/Endsaldo als `AccountBalance`. Zwei Textlagen derselben Auszüge werden vereinheitlicht. Korrektur zu 4.58: comdirect-Wertpapierabrechnungen mit Steuerabschnitt „Geschäftsvorgang Nr.“ (‹Wertpapier›) bleiben Kauf/Verkauf.

**V10:** Periodenauszug bucht das Baader-Verrechnungskonto (`STATEMENT_CASH_HANDLERS`); Tagesauszug ist Information. Baader-Wertpapierabrechnung ist Zweitbeleg der Auszugsbuchung (`TRANSACTION_DOCUMENT_KINDS`, Text-/Instrumenttreffer `_PURCHASE_DOCUMENT_KEYS`) und legt beim Kauf eine Anschaffungstranche an (`_PURCHASE_LOT_KEYS`). Tests `tests/test_baader_statement.py`.

### 4.61 Baader-Kapitalmaßnahmen, Dividendenvarianten und Storno (umgesetzt in 0.33.0, 24. November 2026; Nutzerentscheidungen „Parserauftrag 4.61 jetzt“, „V10-Anbindung jetzt“, „Als Stückabgang buchen“)

**Parser:** Handler `kapitalmassnahme`: „Split“ (Zugang = Ein- − Ausbuchung, `ratio_received` = y − x) und „Kapitalveränderung Bonusaktien“ als `STOCK_SPLIT`; Anschaffungskosten-Neuabrechnung/-Anpassung als `CORPORATE_ACTION_NOTICE`. Handler `dividende` erkennt zusätzlich „Dividende AbzStEntModG“, „Dividende § 27“, „Anpassung Quellensteuer …“, „Neuabrechnung wegen fehlender Kapitalertragsteuer“.

**V10:** Baader-Split/Bonus über `document_actions` (Instrument auch über die WKN; Stichtag = Buchungstag → Bestand vom Vortag, gebucht auf den aktuellen Tagesbestand, damit mehrere Einbuchungen desselben Tags passen). Baader-Dividende per Textbeweis an „Coupons/Dividende“ des Auszugs; Baader-Storno wie comdirect mit Ursprungsgutschrift und Auszugsbelastung verknüpft (ISIN oder Valuta im Text, Belastung bis 60 Tage nach Valuta). Abrechnung mit Total 0,00 bucht nur die Stückbewegung (ausdrückliche Annahme).

### 4.62 Baader-Depotauszug: Position „Kurs nicht vorhanden“ (umgesetzt in 0.34.0, 25. November 2026)

**Parser:** Bestandszeile ohne Kurs mit Stückzahl, Kurs/Kurswert unbekannt; jede Bestandszeile muss erkannt sein. **V10:** unverändert (Position ohne Kurswert wie ING 4.52).

### 4.55 Verlustverrechnung bankneutral (umgesetzt in 0.34.0, Schema 1.22.0, 25. November 2026; Nutzerentscheidung „Vollständig“, für alle Depots nach demselben Schema)

**Parser:** `ParsedDocument.loss_offsets` (`LossOffsetStatement`: Topfstände vorher/nachher, Steuern je Art und Inhaber vorher/nachher/Erstattung, Erstattung gesamt). Quellen: ING-Verlustverrechnung (Hauptbeleg), Baader-Steuerausgleichsrechnung, Jahresstand der Steuer-/Ertragsmitteilungen von comdirect, ING und Baader; comdirect-Steuerkorrektur Vorjahr (Handler `steuerkorrektur`).

**V10:** Migration 0059 `loss_offset_statements`; Adapter legt je Eintrag einen Informationskandidaten `LOSS_OFFSET` an (Konto über IBAN/Kontonummer, Depot über Depotnummer), die Übernahme speichert ihn; Rücknahme über den Import. `list_loss_offsets(tax_year)` (Protocol, Store, Workflow, Fake). Steuerseite: Abschnitt „Verlustverrechnung und Topfstände“ je Bank mit letztem Stand je Topf und allen Läufen (Topfänderungen, Steuern, Erstattung, Beleg). Tests `tests/test_loss_offsets.py`.

### 4.48 ING- und Baader-Vorabpauschale: Aufschlüsselung (umgesetzt in 0.34.0, 25. November 2026)

**Parser:** ING „Vorabpauschale gem. § 18 InvStG“ und Teilfreistellungssatz; Baader Betrag vor Teilfreistellung nur bei einer einzelnen Zeile; Freistellungs- bzw. Steuertopfstand als Jahresstand (4.55).

### 4.63 ING-Depotübersicht (CSV): Gleitkommareste im Export (umgesetzt in 0.35.4, 29. November 2026; Nutzerauftrag „Parserauftrag 4.63 ausführen“)

**Befund (Messung Profil-Neuaufbau 29. November 2026):** Die ING exportiert in einem Teil der Depotübersichten Dezimalzahlen als Darstellung einer binären Gleitkommazahl, z. B. `0.12345000000000003` statt `0.12345` in der Spalte „Stück/Nominale“. Betroffen sind im lokalen Korpus 21 von 133 Dateien (Exporte März 2020 bis November 2021); Spalten: „Gewinn/Verlust (%)“ 58-mal, „Stück/Nominale“ 2-mal, „Gewinn/Verlust“ 1-mal, eine unbenannte Spalte 2-mal. Der Handler `user.ing-wertpapiere`/`depotuebersicht` (4.35) übernimmt den Text unverändert; V10 rechnet exakt und meldet beim Reportabgleich eine Stückabweichung von 3·10⁻¹⁷ gegenüber den PDF-Käufen (eine der 62 ING-CSV-Abweichungen).

**Auftrag Parser:**
1. Eine Dezimalzahl in Mengen-, Betrags- und Prozentspalten der ING-Depotübersicht gilt als Gleitkommarest, wenn sie mindestens 16 signifikante Ziffern hat und nach exakter Dezimalrundung auf 15 signifikante Ziffern (Genauigkeit einer Double-Zahl) höchstens 12 signifikante Ziffern übrig bleiben, das Rauschen also nur in den letzten Stellen steckt (`0.12345000000000003` → `0.12345`, `0.0070999999999999995` → `0.0071`). Dann diesen gerundeten Dezimaltext liefern. Rechnung in Dezimalarithmetik, nicht über Gleitkomma.
2. Jede Bereinigung als Hinweis `ING_CSV_GLEITKOMMAREST_BEREINIGT` je Feld ausgeben; Fundstelle und Originaltext der Zelle bleiben unverändert erhalten.
3. Keine sonstige Rundung: Werte ohne kürzere gleichwertige Darstellung bleiben wie geliefert; keine feste Stellenzahl, keine Rundung „auf 5 Nachkommastellen“.
4. Vollständigkeitsprüfung (Kurswertsumme = Gesamtwert usw., 4.35 Punkt 3) mit den bereinigten Werten; scheitert sie nur wegen der Bereinigung, bleibt der Bestand unvollständig statt nachgerechnet.
5. Tests mit synthetischen CSV-Zeilen: Mengenzelle mit Rest (…000003), Prozentzelle mit Rest (…99995), Zahl mit 17 echten Ziffern (bleibt unverändert), negative Zahl, Zahl mit genau 15 Ziffern (bleibt), unveränderte Fundstelle.

**Umsetzung Parser 0.35.4:** `csv_number` in `plugins/ing.py` für Stück, Einstandskurs, Einstandswert, Bewertungskurs, Kurswert, Gewinn/Verlust und Depot-Gesamtwert; Hinweis mit Schweregrad INFO je Feld (Spalte, Exportwert, verwendeter Wert). „Gewinn/Verlust (%)“ liest der Handler nicht und bleibt unberührt. Im lokalen Korpus tragen genau zwei Exporte den Hinweis (je eine Stückzahl), beide bleiben vollständig.

**V10 (Abweichung vom ursprünglichen Plan „keine Änderung“):** Jeder Parserhinweis machte einen Depotbestand zum Prüffall; die zwei Exporte wären nicht mehr automatisch übernommen worden. Daher sperren beim Depotbestand reine INFO-Hinweise weder `complete_candidate` (`parser_adapter.py`) noch die automatische Annahme (`_can_auto_accept_candidate`); Buchungskandidaten behalten die strenge Regel. Test `tests/test_ing_depot_csv.py`. Messung in einer Profilkopie (beide Exporte zurückgenommen und neu importiert): ING-CSV 62 → 61 Abweichungen, Gesamtzahl der Positionen unverändert, keine Gleitkommareste mehr in den Reportständen.

**Nicht Teil des Auftrags:** comdirect-CSV (dort ebenfalls lange Dezimalstellen gesehen, Spalten nicht geprüft) – bei Bedarf eigener Befund.

### 4.64 FNZ/finvesto-Depotauszug: Stichtag „für den Zeitraum vom … bis …“ und Online-Auszüge (umgesetzt in 0.35.5, 2. Dezember 2026; Nutzerauftrag „Parserauftrag ausführen“)

**Umsetzung Parser 0.35.5:** Stichtag aus dem Bis-Datum des Berichtszeitraums (einzeilig und zerlegt); Bestandsabschnitt endet ohne Gesamtwert am Schutzhinweis/„Depotauszug-Nr.“; VL-Sperrhinweise sind keine Positionen; „Entgeltbelastung Verkauf“ ergibt Hinweis `FNZ_FEE_SALE_UNSUPPORTED` statt Abbruch (Stückabgang weiterhin nicht gebucht). Vollständigkeit mit Depotgesamtwert über die exakte Summe; ohne Gesamtwert gilt nach Nutzerentscheidung (2. Dezember 2026, „als vollständig“) ein Auszug mit genau einer erkannten Position und belegtem Abschnittsende als vollständig (Hinweis `FNZ_DEPOT_SINGLE_POSITION_COMPLETE`, INFO; Gesamtwert bleibt unbekannt). Korpus 151 FNZ-PDFs: 123 unverändert, 20 Depotauszüge mit vollständigem Bestand (5 mit Gesamtwert, 15 Einzelposition), 8 Abbrüche behoben; nicht erkannt bleiben 5 Konto-flex-Auszüge 2026 (zerlegte Textlage) und 2 Eröffnungsanträge. Details in `PARSERAUFTRAG_STATUS.md` des Parser-Repos. **V10:** lokaler Pin 0.35.5, Gesamtsuite 1136 grün. Profilkopie (v034 + FNZ-Ordner, 2. Dezember 2026): alle 20 FNZ-Depotauszüge automatisch als Reportbestand übernommen (letzter 2. Oktober 2026); offen nur die zwei Übertragskandidaten 2023 und die zwei Eröffnungsanträge. Reportabgleich: 25 Positionsstände, 6 stimmig, 2 ohne Erwartung (erster Report), 17 abweichend – erwartbar, solange Entgeltverkäufe und der Anfangsbestand nicht gebucht sind (keine Korrekturbuchung, AGENTS.md). **Offen (Nutzerentscheidung):** Entgeltverkauf als Stückabgang buchen?

**Befund (Probeimport in eine Profilkopie, Parser 0.35.4, 2. Dezember 2026):** Der FNZ-Ordner enthält 15 eindeutige Quartalsdepotauszüge (April 2022 bis Oktober 2026). Alle 15 werden als `fnz.finvesto/depotauszug` erkannt, liefern aber **keinen** `DepotSnapshot`, sondern nur `FNZ_DEPOT_AS_OF_MISSING`. Ursache: `REPORT_AS_OF` erwartet eine eigene Zeile „Depotauszug per/zum/vom ‹Datum›“, „Depotbestand per/zum ‹Datum›“ oder „Stichtag ‹Datum›“. Alle vorliegenden Auszüge weisen den Zeitraum stattdessen als „Depotauszug für Ihr finvesto Depot bei ebase|der FNZ Bank für den Zeitraum vom ‹Datum› bis ‹Datum›“ aus. V10 erhält daher für das FNZ-Depot keinen belegten Bestand; die Stückzahlen auf /neu/bestand bleiben „unbekannt“.

Beobachtete Layoutvarianten (Text maskiert geprüft, keine Werte übernommen):
- **A – ebase (2022–2023):** Zeitraumzeile in einer Textzeile, Kopf „Bestand Depotpositionen“, Positionszeile `Pos. ISIN Anteile Kurs Währung Kursdatum Devisenkurs Bestand EUR`; ein Teil hat „Depotgesamtwert“, ein Teil nicht.
- **B – FNZ Bank (2024–2025):** wie A, Absender FNZ, kein „Depotgesamtwert“.
- **C – FNZ Bank (2026):** Textextraktion liefert ein Wort bzw. eine Zahl je Zeile (Zeitraum, Kopf und Positionswerte zerlegt, Dezimalzahlen als „9“ / „,999999“ getrennt). Der Kopf „Bestand Depotpositionen“ wird über Zeilenumbruch hinweg erkannt; der Zeitraum nicht.
- In allen Varianten folgen Hinweiszeilen zu VL-Sperrfristen („Bis ‹Datum› sind ‹Anteile› Anteile … gesperrt“) innerhalb des Bestandsabschnitts.

Zusätzlich aus den 85 eindeutigen Online-Auszügen: 5 werden als `depotauszug` erkannt und scheitern ebenfalls an `FNZ_DEPOT_AS_OF_MISSING`; 8 brechen mit `FnzFinvestoParseError` ab (4× „keine eindeutige Referenz oder Wertpapierzeile“, 4× „Kein unterstützter FNZ-Umsatz gefunden“); 5 werden nicht erkannt.

**Auftrag Parser:**
1. Stichtag des FNZ-/ebase-Depotauszugs aus „für den Zeitraum vom ‹Datum› bis ‹Datum›“ lesen; Stichtag ist das **Bis-Datum**. Fundstelle auf die Zeitraumangabe. Variante C (zeilenweise zerlegter Text) muss gleich gelesen werden. Fehlt der Zeitraum, bleibt `FNZ_DEPOT_AS_OF_MISSING`.
2. Positionszeilen der Varianten A–C vollständig lesen (Variante C: über Zeilen zerlegte Zahlen wieder zusammensetzen, ohne benachbarte Werte zu vermischen). VL-Sperrhinweise sind keine Positionen und dürfen weder als unerkannte Position (`FNZ_DEPOT_POSITION_UNRECOGNIZED`) gelten noch die Vollständigkeit verhindern. Die gesperrten Anteile optional als Hinweis je Position ausgeben, nicht als eigene Menge.
3. Vollständigkeit: mit „Depotgesamtwert“ wie bisher über die exakte Summe. **Ohne** Gesamtwert bleibt die Vollständigkeit unbekannt (`DEPOT_TOTAL_MISSING`), außer der Beleg weist ein anderes belegtes Abschlusskriterium aus. Kein nachgerechneter Gesamtwert. Bitte im Ergebnis berichten, ob ein solches Kriterium existiert, denn V10 benötigt für die Fortschreibung (AGENTS.md: „bestätigter Finanzreport“) eine Aussage zur Vollständigkeit; die Entscheidung darüber trifft der Nutzer.
4. Die 5 als `depotauszug` erkannten Online-Auszüge nach Punkt 1 prüfen; handelt es sich nicht um Bestandsauszüge, die Erkennung korrigieren.
5. Die 8 Abbrüche je Ursache klassifizieren: unterstützbares Umsatzlayout → lesen; nicht unterstützter Inhalt → als nicht unterstützter Belegtyp bzw. Hinweis enden statt mit Ausnahme. Die 5 nicht erkannten Online-Auszüge nach Typ benennen (nur Typ, keine Inhalte).
6. Tests ausschließlich synthetisch: Zeitraumzeile einzeilig und zerlegt; mit und ohne Depotgesamtwert; Summenabweichung; VL-Sperrhinweis im Bestandsabschnitt; Fremdwährungsposition mit Devisenkurs; fehlender Zeitraum (negativ); unerkannte Positionszeile (negativ). Korpusvergleich ohne Verschlechterung, exakte Dezimalwerte, JSON-Rundlauf.

**V10 (nicht Teil dieses Parserauftrags, getrennt zu entscheiden):** Nach Lieferung Pin aktualisieren, die FNZ-Depotauszüge in einer Profilkopie neu einlesen und Bestand gegen die Stückbewegungen aus den Umsatzabrechnungen abgleichen. Offen außerdem: zwei `TRANSFER`-Kandidaten aus Online-Auszügen 2023 (vermutlich Anfangsbestand) warten auf Prüfung; `REINVESTMENT` aus `umsatzabrechnung` ist in `V10_BOOKING_HANDLER_KINDS` nicht freigegeben.

**Deka (nur Befund, kein Parserauftrag):** Die 38 Deka-PDFs wurden alle erkannt; Bestandsreports kommen an. Ausschüttung und „Kauf aus Ertrag“ liest der Parser bereits (`DIVIDEND`/`REINVESTMENT`, Geld `EXPECTED`); dass sie nicht gebucht werden, liegt an der fehlenden V10-Freigabe für `user.deka-quartalsbericht/quartalsbericht` und am fehlenden Geldkonto – V10-Entscheidung (V10-140). Kaufkurs/Kaufwert/Wertentwicklung stehen in den Deka-Berichten nicht.

### 4.65 finanzen.net-zero-Depotübersicht (Baader) als CSV-Export (umgesetzt lokal in Parser 0.35.6; Nutzerauftrag 2. Dezember 2026)

**Anlass:** Die Baader-Quartalsaufstellung liefert je Position nur Stück und Kurswert (letzter Report im Arbeitsprofil: alle 14 Positionen ohne Kaufwert, G/V und Einstandskurs). Auf /neu/bestand steht für das zero-Depot daher „nicht belegt“, und der letzte Report liegt mehrere Monate zurück (30. Juni 2026). Der Nutzer hat Webexporte der zero-App „ZERO-pos-TT.MM.JJJJ.csv“ (bisher zwei, Oktober und November 2026). Sie enthalten Kaufkurs, Kaufwert und Erfolg je Position. Bisher erkennt kein Handler diese Dateien.

**Aufbau (lokal geprüft, Werte maskiert):** UTF-8 mit BOM, CRLF, Trennzeichen `;`, deutsches Zahlenformat (Tausenderpunkt, Dezimalkomma; Kaufkurs bis 8 Nachkommastellen), jede Zeile mit abschließendem `;`. Genau eine Kopfzeile, danach je Position eine Zeile, **keine** Summenzeile, **keine** Depotnummer und **kein** Exportdatum im Inhalt. Kopf (15 Spalten):

`Name;ISIN;WKN;Art;Anzahl;Verfügbar;Kaufkurs;Kaufwert;Kurs;Kurszeit;Kursdatum;Wert;Erfolg [%];Erfolg [EUR];Notiz`

`Art` im Korpus: `AKTIE`, `ETF`. Negative Werte mit führendem `-`. Ein getrennter Export `ZERO-pos-krypto-….csv` hat 14 Spalten (ohne WKN, `Art` = `KRYPTO`) und ist **nicht** Teil dieses Auftrags (Baader-Krypto bleibt gesperrt). Der Order-Export `ZERO-orders-….csv` ist ebenfalls nicht Teil des Auftrags.

**Auftrag Parser (neuer Handler, z. B. `baader.pdf`/`zero_depotuebersicht` oder eigenes Modul):**
1. Erkennung ausschließlich über die exakte Kopfzeile (BOM optional, Groß-/Kleinschreibung der Spaltennamen wie geliefert) und `.csv`-Extraktion (`extract_csv`). Krypto-Kopf (14 Spalten, ohne WKN) wird nicht erkannt.
2. Je Position: ISIN (Pflicht, gültige Prüfziffer), WKN, Name, Stück = `Anzahl` (nicht `Verfügbar`), Einstandskurs = `Kaufkurs`, Kaufwert = `Kaufwert`, Kurs = `Kurs`, Kursdatum = `Kursdatum`, Kurswert = `Wert`, G/V = `Erfolg [EUR]`, Währung EUR (alle Betragsspalten sind EUR). `Erfolg [%]` wird nicht gelesen (V10 rechnet die Quote selbst). `Art` optional als Hinweis auf die Anlageklasse, keine Pflicht. Fundstelle = Originalzeile. Exakte Dezimalwerte, keine Rundung.
3. **Stichtag:** Der Inhalt nennt kein Exportdatum. Vorschlag: Datum aus dem Dateinamen `ZERO-pos-TT.MM.JJJJ.csv` (Fundstelle Dateiname); ohne lesbares Datum im Namen kein Bestand (`ZERO_CSV_DATUM_UNBEKANNT`, Fehler). Das Kursdatum je Position bleibt davon getrennt. **Nutzerentscheidung nötig**, ob der Dateiname als Beleg des Stichtags zulässig ist (Alternative: kein Stichtag → kein Report).
4. **Depot:** Keine Depotnummer im Inhalt. Parser liefert die Depotnummer als unbekannt, Bank „Baader Bank“. Die Zuordnung zum Depot ist V10-Sache (siehe unten); der Parser rät keine Nummer.
5. **Vollständigkeit:** Es gibt keine Summenzeile. Vorschlag: `COMPLETE` nur, wenn alle Datenzeilen erkannt sind, jede ISIN höchstens einmal vorkommt und je Position die Konsistenzprüfung |Anzahl × Kurs − Wert| ≤ 0,01 EUR sowie |Wert − Kaufwert − Erfolg [EUR]| ≤ 0,01 EUR besteht; Fundstelle = Kopfzeile. Sonst unbekannt mit `ZERO_CSV_ZEILE_UNERKANNT`, `ZERO_CSV_ISIN_DOPPELT` (Fehler, kein Bestand) bzw. `ZERO_CSV_WERT_ABWEICHEND` (Warnung je Position). Lokal nachgerechnet: beide vorhandenen Exporte bestehen in allen Zeilen (Anzahl × Kurs weicht höchstens um 0,005 EUR ab, Wert − Kaufwert − Erfolg exakt 0). **Nutzerentscheidung nötig**, ob ein Export ohne Summenzeile so als vollständig gelten darf (Präzedenz: FNZ-Einzelposition 4.64).
6. Abweichender Kopf (fehlende Pflichtspalte, andere Spaltenzahl, in Tabellenkalkulation umgespeichert) → `ZERO_CSV_LAYOUT_UNBEKANNT` (Fehler), keine Werte, keine Rekonstruktion.
7. Tests ausschließlich synthetisch: vollständiger Export mit Aktie und ETF, Bruchstücke mit 3 und 8 Nachkommastellen, negativer Erfolg, Tausenderpunkt, Dateiname ohne Datum, Krypto-Kopf nicht erkannt, doppelte ISIN, verschobene Spalten, Konsistenzabweichung, BOM/CRLF. Korpusvergleich ohne Verschlechterung, JSON-Rundlauf.

**V10 (getrennt, nach Lieferung):** Handler in `REPORT_SNAPSHOT_HANDLERS` aufnehmen; Depotzuordnung ohne Depotnummer festlegen (Vorschlag: genau ein aktives Depot der Bank Baader im Profil → automatisch, sonst Auswahl in der Vorschau); Reportabgleich wie bei ING-/comdirect-CSV (Export zeigt den Stand vor Tagesbuchungen, V10-Regel vom 29. November 2026). Danach zeigt /neu/bestand für das zero-Depot Kaufwert, Kaufkurs und Wertentwicklung zum Exportstichtag; für ältere Stichtage bleibt der Kaufwert unbelegt.

**Nutzerentscheidungen 2. Dezember 2026 („Ja, beide“):** (a) Der Dateiname `ZERO-pos-TT.MM.JJJJ.csv` belegt den Stichtag. (b) Ein Export ohne Summenzeile gilt bei bestandener Zeilenprüfung (Punkt 5) als vollständig.

**Umsetzung Parser 0.35.6 (lokal):** Handler `baader.pdf`/`zero_depotuebersicht`, Modul `plugins/baader_zero_csv.py`; Felder, Stichtag, Vollständigkeit und Hinweise wie oben. Abweichung zu Punkt 6: Da die Erkennung die vollständige Kopfzeile verlangt, wird ein abweichender Kopf nicht erkannt (kein Handler) statt mit `ZERO_CSV_LAYOUT_UNBEKANNT` gemeldet. Fundstelle des Stichtags ist der Dateiname (`source_ref` `filename`). Parsertests 8 (synthetisch), Parsersuite 569 bestanden, Ruff sauber; Details in `PARSERAUFTRAG_STATUS.md` des Parserpakets.

**Umsetzung V10:** `("baader.pdf", "zero_depotuebersicht")` in `REPORT_SNAPSHOT_HANDLERS` und `V10_ADDITIONAL_HANDLERS`. Der Parseradapter übergibt bei CSV-Dokumenten den ursprünglichen Dateinamen (die Ablage speichert unter internem Namen). Depotzuordnung ohne Depotnummer: genau ein aktives Wertpapierdepot mit Depotnummer im Kontext der Bank („baader bank“) → automatisch; bei mehreren bleibt „eindeutige Depotzuordnung fehlt“, Auswahl über das Depot beim Import. Tests `tests/test_zero_depot_csv.py` (4). Lokaler Parser-Pin 0.35.6.

**Messung (Probeimport in eine Kopie des Arbeitsprofils, 2. Dezember 2026):** beide Exporte (Oktober, November 2026) je 14 Positionen vollständig, automatisch dem Baader-Depot zugeordnet, alle Wertpapiere zugeordnet, übernommen. Bestand am Exportstichtag: 14 von 14 Positionen mit Kaufwert und G/V. Abgleich Oktober-Export gegen Vorreport plus Stückbewegungen: 14 von 14 ohne Abweichung; November-Export: 11 ohne, 3 mit Abweichung (letzte Baader-Stückbewegung im Profil 29. September 2026, Oktober-Abrechnungen fehlen im Profil). Krypto-Exporte und Orderliste werden nicht erkannt.

### 4.66 Renault Bank direkt: PDFs ohne Kennwort öffnen, Kontoauszug und Festgeld-Zinsmitteilung (Parser 0.36.0 und V10 umgesetzt; Profilimport und Prüfungen offen; Nutzerauftrag 2. Dezember 2026)

**Anlass:** Das Plugin `renault.kontoauszug` führt sechs Handler nur als Metadaten (`METADATA_ONLY`); im Arbeitsprofil gibt es kein Renault-Konto. Der Nutzerkorpus umfasst 200 PDFs (199 eindeutig), davon 4 fälschlich abgelegte Baader-Belege. Bisher galten 196 als „passwortgeschützt“ (V10-168). **Befund 2. Dezember 2026:** Sie sind nur verschlüsselt (Rechtebeschränkung). Alle öffnen mit **leerem Benutzerkennwort**: 65 mit RC4 (V2/R3), 131 mit AES-128 (V4/R4, `/AESV2`). PDFium liest alle 200 ohne Kennwort.

**Teil 1 – Extraktion (Voraussetzung):**
1. `extraction/pdf.py`: Bei verschlüsseltem PDF ohne übergebenes Kennwort zuerst `decrypt("")` versuchen. `PasswordProtectedPdfError` nur, wenn weder das leere noch das übergebene Kennwort öffnet. Ein falsches übergebenes Kennwort bleibt ein Fehler; ein PDF mit leerem Kennwort öffnet auch, wenn zusätzlich eines übergeben wurde.
2. AES: pypdf braucht dafür `cryptography` (in keiner der beiden Umgebungen installiert). **Nutzerentscheidung 2. Dezember 2026: über PDFium, keine neue Abhängigkeit.** Ein verschlüsseltes PDF, das pypdf mangels AES-Unterstützung nicht entschlüsseln kann, wird mit PDFium (optionales Extra `pdfium`, `pypdfium2`) mit leerem bzw. übergebenem Kennwort gelesen. Dieselbe Vorbereitungsstufe (`prepare_pdf`) und Qualitätsbewertung wie bisher; die Extraktorkennung im Seitenergebnis nennt PDFium. Fehlt `pypdfium2`, eine eigene, verständliche Fehlermeldung („AES-verschlüsseltes PDF benötigt die optionale PDFium-Extraktion“), nicht „passwortgeschützt“.
3. `prepare_pdf` und ein ggf. erneutes Öffnen der Quelle müssen dieselbe Entschlüsselung nutzen.
4. Tests synthetisch: erzeugte PDFs mit leerem Benutzerkennwort (RC4 und AES), mit echtem Benutzerkennwort (ohne/mit richtigem/mit falschem Kennwort) sowie unverschlüsselt.

**Korpus (maskiert ausgewertet, lesend):** 162 Kontoauszüge, 13 Jahressteuerbescheinigungen, 7 Festgeld-Zinsmitteilungen, ein Freistellungsauftrag, außerdem Festgeld-Vertragsunterlagen, Fälligkeitshinweise, Willkommens- und AGB-Schreiben. Konten (je IBAN): Tagesgeld Einzelkonto 2016–2025 (112 Auszüge), gemeinschaftliches Tagesgeld „Eheleute“ (39), weiteres Tagesgeld 2026 (1), drei Festgeldkonten 2023–2025 (11). Dateinamen sind nicht verlässlich (Jahresangaben teils falsch); maßgeblich ist der Inhalt.

**Teil 2 – Handler `kontoauszug` (Tagesgeld und Festgeld), zwei Layouts:**
- **Layout A (2016–2020):** Titel „KONTOAUSZUG Nr. ‹n›/‹Jahr›“, Kontonummer und IBAN im Kopf, Spalten „DATUM BUCHUNGSVORGANG SOLL HABEN“. Beträge mit nachgestelltem Vorzeichen (`1.234,56+` / `-`). Buchungsdatum `TT.MM.` ohne Jahr, optional „Wertstellung: TT.MM.“. Folgezeilen sind Gegenpartei und Verwendungszweck. Rahmen: „ALTER KONTOSTAND VOM … IN EUR“, „GESAMTUMSATZ“, „NEUER KONTOSTAND VOM … IN EUR“. Vorgänge im Korpus: Überweisungs-Gutschrift, Dauerauftrag-Gutschrift, Internet-Euro-Überweisung, Gutschrift, Zinsen/Kontoführung. Eine Folgeseite „MITTEILUNG / RECHNUNGSABSCHLUSS“ zeigt Zinsperioden mit Satz, „Summe Zinsen/Kontoführung“ und „Abschlusssaldo“; das ist eine **Aufschlüsselung** der Buchung „Zinsen/Kontoführung“ und keine weitere Buchung. „KONDITIONSÄNDERUNGEN“ ist ein reiner Hinweis.
- **Layout B (ab 2020):** Kopfblock mit „Tagesgeld“ bzw. „Festgeld“ als Produkt, Titel „Kontoauszug“ (ab 2025 teils gesperrt „K o n to a u s z u g“), „EUR-Konto“, IBAN. Spalten „Bu-Tag Wert Vorgang“, Beträge mit `H`/`S`. Rahmen: „alter Kontostand vom …“ / „neuer Kontostand vom …“. Vorgänge: Überweisungsgutschr., Abschluss (Habenzins brutto), Kapitalertragsteuer aus …, Solid.-Zuschlag aus … (je eigene S-Buchung mit Steuerbezug „per ‹Datum› KT…“), Kapitalertragsteuer/Solidaritätszuschlag (ohne „aus“), Umbuchung, Zins ‹Satz›, Fälligkeit, Spar/Fest/Termingeld. Die mit „>“ eingerückten Zeilen im Abschlussblock (Kapitalertragsteuer, „aus … Habenzins“, Solidaritätszuschlag) sowie die Zinszeilen „‹Satz›% Habenzins …“ sind **Detail** der Abschlussbuchung bzw. Vorschau der folgenden Steuerbuchungen: nicht als eigene Bewegung, Steuern nicht doppelt.
- **Ausgabe:** Konto (IBAN, Kontonummer, Produkt → Tagesgeld/Festgeld, Währung EUR), Anfangs- und Endsaldo mit Datum, je Buchungszeile eine tatsächliche Geldbewegung (Buchungstag, Wertstellung, Betrag mit Vorzeichen, Vorgang, Gegenpartei und Verwendungszweck soweit gedruckt) mit Fundstelle. Jahr der Buchungsdaten aus dem Auszugszeitraum, beim Jahreswechsel (Dezemberbuchung im Januarauszug) passend zum Zeitraum. Zinsabschluss als Zinsgutschrift, KapSt und Soli als Steuerbelastung mit Bezug zur Zinsbuchung (Steuerkomponenten nach vorhandenem Muster, z. B. pbb direkt 4.33).
- **Saldenprüfung:** Anfangssaldo + Summe der Buchungen = Endsaldo, sonst `BALANCE_MISMATCH` (Fehler). In Layout A zusätzlich „GESAMTUMSATZ“ und in Layout B der Abschlussblock gegen die Abschlussbuchung prüfen (Summe Habenzins = Abschlussbetrag; KapSt/Soli im Detail = folgende Steuerbuchungen).
- Unbekannte Vorgangszeile → Hinweis mit Fundstelle, Auszug bleibt unvollständig; keine Rekonstruktion.

**Teil 3 – Handler `zinsmitteilung` (Festgeld):** „Zinsmitteilung Festgeld ‹Konto› – keine Steuerbescheinigung –“: Kontosaldo, Zinssatz, Laufzeit, Zinszeitraum, Zinsen, einbehaltene KapSt und SolZ, Kontosaldo neu. Die zugehörige Bewegung steht im Festgeld-Kontoauszug. Die Mitteilung ist daher ein **Zweitbeleg bzw. eine Information**, keine zweite Buchung. Prüfung: Kontosaldo + Zinsen − KapSt − SolZ = Kontosaldo neu (sonst Hinweis).

**Teil 4 (nachrangig, eigener Schritt):** `steuerbescheinigung` (Jahressteuerbescheinigung, Standardformular wie bei anderen Banken) und `freistellungsauftrag` (Freistellungsauftrag je Steuerjahr, Datenregel FSA). `umsatzuebersicht` und `archiv` bleiben Metadaten; Vertrags- und Anschreiben werden nicht erkannt.

**Tests ausschließlich synthetisch:** Layout A mit Gutschriften, Überweisung (Soll), Zinsen/Kontoführung und Rechnungsabschluss-Seite (keine Doppelbuchung). Layout B Tagesgeld mit Abschluss, KapSt und Soli (Detailzeilen nicht doppelt). Layout B Festgeld mit Umbuchung, Zins und Fälligkeit. Jahreswechsel, Saldenabweichung, unbekannter Vorgang, gesperrter Titel „K o n to a u s z u g“. Zinsmitteilung mit stimmiger und abweichender Rechnung. Extraktion wie Teil 1. Korpusvergleich: alle 162 Auszüge erkannt, Saldenprüfung je Auszug, keine Verschlechterung anderer Banken.

**V10 (getrennt, nach Lieferung):** Freigabe von `("renault.kontoauszug", "kontoauszug")` in `STATEMENT_CASH_HANDLERS`/`V10_ADDITIONAL_HANDLERS`. Kontozuordnung über die IBAN (Kontext „renault“). Der Nutzer legt die Konten an (Tagesgeld als `savings`, Festgeld als `fixed_term`, Gemeinschaftskonto als eigenes Konto). Zinsmitteilung als Zweitbeleg der Auszugsbuchung. Nach V10-168 kein Kennwortdialog mehr nötig für diese Belege.

**Lieferung Parser 0.36.0 (2. Dezember 2026, Parser-Commit `293f08b`):** Teile 1–3 umgesetzt (Details: `PARSERAUFTRAG_STATUS.md` im Parserpaket). Korpus: alle 199 eindeutigen PDFs lesbar; 162 Kontoauszüge und 7 Zinsmitteilungen erkannt, alle ohne Hinweis (526 Buchungen); Saldenkette je IBAN lückenlos. Zinswertstellung „30.02.“ (30/360) bleibt als Datum unbekannt; Erstauszug ohne Datum des alten Kontostands. **Befund:** 14 Auszüge liegen inhaltsgleich doppelt vor (andere Dateibytes; 12 beim Gemeinschaftskonto) – der Dokumenthash schützt hier nicht.

**V10-Stand (2. Dezember 2026, Commit `d2340c9`):** Pin 0.36.0; `("renault.kontoauszug", "kontoauszug")` in `STATEMENT_CASH_HANDLERS`, `V10_ADDITIONAL_HANDLERS` und `V10_BOOKING_HANDLER_KINDS` sowie in der Übernahmefreigabe des Stores (`_is_released_booking_candidate`), jeweils nur `CASH_BOOKING`; `zinsmitteilung` als Informationsbeleg. Nach Entscheidung (c) übergibt der Adapter (`_renault_cash_events`) alle Auszugszeilen als Geldbuchung: Vorgang (z. B. „Abschluss“, „Kapitalertragsteuer aus“) vor dem Verwendungszweck, Steuerdetails werden nicht übernommen. Damit greifen Kein-Treffer-Neuanlage und Dublettenabgleich der Kontoauszüge; ein inhaltsgleicher Doppelauszug wird nur verknüpft. Kontozuordnung über die IBAN im Kontext des Banknamens: Konto mit Bank **„Renault Bank direkt“** anlegen (Kontext der Kennung = Bankname kleingeschrieben). Test `tests/test_renault_statement_import.py`. Korpus über den Adapter (leere Datenbank): 162 Auszüge mit 526 Geldbuchungen, 7 Zinsmitteilungen als Information, keine Ausnahme. **Nicht geschehen:** Import ins Arbeitsprofil (Konten fehlen noch), Browser-Nutzerprüfung, unabhängige Prüfung.

**Nutzerentscheidungen:** (a) AES über PDFium (2. Dezember 2026). (b) Gemeinschaftliches Tagesgeld („Eheleute“) wird in Portman geführt, ganz (3. Dezember 2026; eigenes Konto mit Bank „Renault Bank direkt“). (c) Renault-Auszugszeilen als Geldbuchung (`CASH_BOOKING`) mit Vorgangstext übernehmen, Zins-/Steuerart nur im Text (2. Dezember 2026).

**Nebenbefund pbb/finvesto (geprüft 3. Dezember 2026, Nutzerauftrag „prüfen“):** Kontoauszüge von pbb direkt (`user.pbb-direkt`/`kontoauszug`) und finvesto Konto flex (`fnz.finvesto`/`kontoauszug`) sind in V10 **nicht übernehmbar**. Probe in einer Wegwerfdatenbank mit den synthetischen Texten der bestehenden Tests: Vorschau ordnet das Konto über die IBAN zu, Zeilen sind `INTEREST_CREDIT` (pbb) bzw. `TRANSFER` (finvesto) mit `BANK_REFERENCE_MISSING`, keine automatische Aktion; auch nach ausdrücklichem „Annehmen“ lehnt der Commit ab („Unvollständige Kandidaten können nicht übernommen werden“). Ursachen: (1) Kein-Treffer-/Dublettenprüfung und Toleranz der fehlenden Bankreferenz gelten nur für `CASH_BOOKING`-Zeilen; (2) beide Handler fehlen in `_is_released_booking_candidate`. Bestehende Tests prüfen nur die Vorschau, keinen Commit. Arbeitsprofil (lesend): 32 finvesto-Kontoauszüge importiert, nur 1 Ereignis mit einem solchen Beleg verknüpft; keine pbb-Kontoauszüge.

**Korrektur (Nutzerentscheidung 3. Dezember 2026 „wie Renault“):** pbb- und finvesto-Kontoauszüge werden wie Renault als Geldbuchung übernommen. `V10_STATEMENT_AS_CASH_HANDLERS` (pbb, finvesto, Renault) → `_statement_cash_events`: alle Zeilen `CASH_BOOKING`, Vorgang (z. B. „Zinsabschluss …“, „Überweisung“) vor dem Verwendungszweck, Steuer-/Entgeltdetails nicht übernommen; Bewegungsart (z. B. Zinsgutschrift) bleibt an der Geldbewegung. `V10_BOOKING_HANDLER_KINDS` und `_is_released_booking_candidate` je nur `CASH_BOOKING`. Tests: `tests/test_statement_cash_import.py` (je Bank Neuanlage, Saldo, inhaltsgleicher Zweitauszug nur verknüpft), angepasst `test_pbb_parser_handoff.py`, `test_fnz_vl_import.py`; V10-Suite 1151 bestanden. **Nachbuchung Arbeitsprofil (3. Dezember 2026, mit Sicherung vorher):** Von den 32 finvesto-Auszügen enthalten 30 keine Buchungszeile (nur Anfangs-/Endsaldo, bleiben Information); die übrigen 2 mit je einer Buchung wurden neu ausgewertet und übernommen (Kein-Treffer-Neuanlage, keine Konflikte); der Kontostand entspricht danach den Salden beider Auszüge. Vorgangstext: finvesto druckt Valuta und Belegnummer ohne Leerzeichen; der Adapter trennt beides ab. **Nicht geschehen:** unabhängige Prüfung, Browser-Nutzerprüfung.

### 4.67 ING-Depotübersicht im aktuellen Exportformat (Parser 0.37.0 und V10 umgesetzt; Nutzerauftrag 3. Dezember 2026)

**Anlass:** Der aktuelle Webbanking-Export der ING-Depotübersicht ist Windows-1252-kodiert, trennt mit Semikolon und schreibt deutsche Zahlen. Parser 0.36.0 lehnte ihn ab (`CsvExtractionError`, nach Umkodierung `ING_CSV_ZEILE_UNERKANNT` je Zeile); bisher war eine Umwandlung in das ältere Exportformat (Komma, Punktdezimal, Prozent als Bruch) nötig.

**Lieferung (Parser 0.37.0, Details in `PARSERAUFTRAG_STATUS.md`):** CSV-Extraktion liest Nicht-UTF-8 als Windows-1252 (undefinierte Bytes bleiben Fehler, Kodierung in den Metadaten); der ING-Handler erkennt den Trenner an der Kopfzeile und überträgt deutsche Zahlen exakt in Punktschreibweise. Älteres Format unverändert.

**V10:** Pin `requirements-parser-local.txt` auf 0.37.0; Adaptermeldung nennt beide Kodierungen. Tests `tests/test_ing_depot_csv.py`: Semikolon-Export in Windows-1252 wird vollständig übernommen; nicht lesbare Bytes bleiben `INVALID_DOCUMENT`. **Arbeitsprofil:** Die Depotübersicht vom 3. Dezember 2026 wurde vor dieser Änderung über eine umgewandelte Kopie übernommen (22 Positionen belegt, ohne Stückabweichung). **Nicht geschehen:** unabhängige Prüfung, Browser-Nutzerprüfung.

### 4.68 Ex-post-Kostenausweis comdirect und ING (Parser 0.38.0 und V10 umgesetzt; Nutzerauftrag 3. Dezember 2026, V10-181)

**Anlass:** Die Banken weisen jährlich die tatsächlich angefallenen Kosten aus (MiFID II ex post), je Depot und je Wertpapier. V10-180 zeigte bisher nur eine TER-Schätzung. Der comdirect-Jahresreport lief über `kosteninformation_mifid_ii` und lieferte nur den ersten Treffer je Kostenart. Die ING-Kostenaufstellung wurde nicht erkannt.

**Lieferung (Parser 0.38.0, API 0.18, Schema 1.24.0; Details in `PARSERAUFTRAG_STATUS.md`):**
- Neuer bankneutraler Vertrag `ParsedDocument.cost_reports` (`CostReport`/`CostReportPosition`/`CostReportLine`, Kostenarten `CostCategory`).
- Handler `user.comdirect-ertraege`/`kostenreport_jahr` (beide Jahrgangs-Layouts; ohne WKN nur Bankname) und `user.ing-wertpapiere`/`kostenaufstellung`.
- Je Ebene gilt Dienstleistung + fremd/Fremdwährung + Produkt = Gesamt, sonst Fehler. Unbekannte Kostenzeilen sind Fehler. Rundungsabweichungen der Positionssumme ergeben die Warnung `COST_REPORT_POSITIONS_DIFFER`.

**V10:**
- **Pin und Migration:** Pin 0.38.0. Migration `0062_cost_reports.sql` legt die Tabellen `cost_reports` und `cost_report_positions` an. Rücknahme über den Import, Abfragen sehen nur übernommene Importe.
- **Adapter:** Der Adapter liefert einen Informationskandidaten `COST_REPORT` (keine Buchung). Beide Handler stehen in `V10_INFORMATION_HANDLERS`, der ING-Handler zusätzlich in `V10_ADDITIONAL_HANDLERS`.
- **Depot-Zuordnung:** Das Depot wird nur bei eindeutigem Treffer zugeordnet:
  - ING über die Depotnummer.
  - comdirect über den bestehenden Depotvorschlag zur Stammnummer: Kundennummer ohne dreistellige Filialnummer.
- **Wertpapier-Zuordnung bei der Übernahme:** über ISIN, dann WKN, dann exakt gleichen Namen (Stammdaten oder Name laut Finanzreport/Depotübersicht); es werden keine Wertpapiere angelegt.
- **Abfrage:** `list_cost_reports(depot_account_id, instrument_id)` liefert `CostReportRecord`.
- **Depotentwicklung:** `DepotYear.reported_costs` enthält die Gesamtkosten eines Kalenderjahr-Ausweises. Auf der Depotseite ersetzt dieser Wert in der Spalte „Laufende Kosten“ die TER-Schätzung, gekennzeichnet „laut Kostenausweis“.
- **Wertpapierseite:** neuer Abschnitt „Kostenausweise der Banken“ je Jahr mit allen Kostenarten.
- **Tests:** `tests/test_cost_reports.py`.

**Offen:**
- finvesto „Individuelle Kosteninformation (Ex-post)“ (eigener Aufbau).
- Unabhängige Prüfung (Schema).
- Browser-Nutzerprüfung.

### 4.69 Baader-Wertpapierabrechnung: Mindermengenzuschlag ohne Zusatz „Finanzen.net“ (Parser 0.38.1 und V10 umgesetzt; Nutzerauftrag 3. Dezember 2026)

**Anlass:** Beim Import des Baader-Postbox-Exports vom 3. Dezember 2026 ist eine Kaufabrechnung vom November 2026 mit `PARSER_ERROR` gescheitert: „Baader-Kurswert, Gebühren und Steuern passen nicht zum Abrechnungsbetrag“. `plugins/baader.py` (`_trade`) erkennt die Gebühr nur unter der Bezeichnung `Mindermengenzuschlag Finanzen.net`. So steht sie in allen zehn älteren Abrechnungen mit Zuschlag im Korpus (2023 bis Oktober 2025). Die neue Abrechnung druckt nur noch `Mindermengenzuschlag`, danach Währung und Betrag. Der Zuschlag fehlt deshalb in der Summe, und die Betragsprüfung schlägt fehl. Folge in V10: Die Geldbuchung kommt aus dem Monatsauszug, die Stückzahl fehlt. Im Arbeitsprofil ist sie nach Nutzerentscheidung von Hand nachgetragen.

**Auftrag Parser:**
1. Gebührenzeile `Mindermengenzuschlag`, optional gefolgt von `Finanzen.net`, als Gebühr lesen. Betrag, Währung, Fundstelle und Betragsprüfung bleiben wie bisher. Andere unbekannte Kosten- oder Gebührenzeilen bleiben ein Fehler: keine allgemeine „…zuschlag“-Erkennung, keine Rekonstruktion aus der Differenz.
2. Prüfen, ob der Mindermengenzuschlag auch in Verkaufsabrechnungen vorkommt und dort richtig wirkt (Abzug vom Kurswert).
3. Tests ausschließlich synthetisch: Kauf mit `Mindermengenzuschlag` (neue Form), Kauf mit `Mindermengenzuschlag Finanzen.net` (alte Form, unverändert), Kauf ohne Zuschlag, unbekannte Gebührenzeile → weiterhin Fehler. Korpusvergleich: alle Baader-Abrechnungen ohne Verschlechterung; die neue Abrechnung wird gelesen.

**V10 (nach Lieferung):** Parser-Pin anheben. Die betroffene Abrechnung erneut einlesen: Sie ergänzt dann als Zweitbeleg die vorhandene Kaufbuchung. Die von Hand nachgetragene Stückzahl muss dabei erhalten bleiben und darf nicht doppelt gezählt werden. Diesen Fall im Profil prüfen.

**Lieferung Parser 0.38.1 (Details in `PARSERAUFTRAG_STATUS.md`):** Punkt 1 umgesetzt. Zu Punkt 2: Verkäufe nutzen dieselbe Zeile und ziehen den Zuschlag ab, ein Test deckt beide Formen ab. Korpus: alle 189 eindeutigen Baader-Abrechnungen gelesen, 11 mit Zuschlag. Parsersuite 598 bestanden.

**V10:**
- **Pin und Tests:** Pin `requirements-parser-local.txt` auf 0.38.1. V10-Baadertests (Auszug, Dividende, Depotauszug, Vorabpauschale, zero-CSV, offene Stückzahlen) 30 bestanden.
- **Arbeitsprofil** (Sicherung vorher, Probe zuerst an einer Kopie):
  - Die Abrechnung wird jetzt gelesen. Sie wird als offener Zweitbeleg abgelegt, weil die Kaufbuchung aus dem Monatsauszug schon besteht.
  - „Vorschläge aktualisieren“ ordnet sie nicht automatisch zu: Ihr Datum ist die Valuta, nicht der Buchungstag, daher nur ein naher Treffer. Es bleibt genau ein Vorschlag.
  - Der Beleg wurde dieser Kaufbuchung zugeordnet. Die Stückzahl zählt nur einmal, das Depot zeigt zum Stichtag ohne Abweichung.

**Kernbefund und Korrektur (Nutzerauftrag 3. Dezember 2026):**
- **Befund:** Die Tranche des Kaufs blieb ohne Einstand. `_link_complement` legt eine Tranche mit Einstand nur an, wenn der Kauf-Zweitbeleg eine neue Stückposition einfügt. Die von Hand nachgetragene Position (`resolve_unknown_quantities`, Tranche mit unbekanntem Einstand) war schon vorhanden, der Beleg wurde nur verknüpft.
- **Korrektur (`sqlite_store.py`):**
  - Trifft ein Kauf-Zweitbeleg eine gleiche, schon vorhandene Stückposition, deren Tranche weder Einstand noch Gebühr hat, ergänzt `_complete_existing_purchase_lot` beides. Es gilt dieselbe Regel wie bei einer neuen Tranche (`_purchase_lot_cost`, aus `_insert_purchase_lot` herausgelöst): Einstand = einzige Belastung der Buchung, Gebühr aus der Abrechnung.
  - Ein bekannter Wert wird nie überschrieben.
  - Die Änderung wird als Beitrag `lot_cost:<lot_id>` festgehalten. Die Rücknahme des Imports setzt Einstand und Gebühr wieder auf unbekannt, sofern sie unverändert sind. Stückposition und manuelle Herkunft bleiben.
- **Tests:** in `tests/test_baader_statement.py` (Stückzahl von Hand, Abrechnung abgelegt und zugeordnet, danach Rücknahme; bekannter Einstand bleibt). Der erste Test schlug ohne Korrektur fehl.
- **Profil** (Sicherung vorher, Probe an einer Kopie): Zuordnung gelöst und neu zugeordnet. Die Tranche hat jetzt Einstand und Gebühr, die Stückzahl ist unverändert, das Depot zeigt zum Stichtag keine Abweichung.

**Offen:**
- Unabhängige Prüfung (Tranchen und Rücknahme).
- Nicht geprüft: Wie sich der Nachtrag auswirkt, wenn ein Verkauf die Tranche vorher schon verbraucht hat. Dafür gibt es keinen Test.

### 4.70 Baader-Kryptoabrechnung (Kauf) (Parser 0.39.0 und V10 umgesetzt; Nutzerauftrag 4. Dezember 2026)

**Anlass:** Die monatlichen Baader-Abrechnungen „Kryptogeschäft“ (Sparplan auf ‹Kryptowert›) hatten keinen Handler. Die Geldseite steht schon im Perioden-Kontoauszug als Buchung „Krypto Kauf KRY … ‹Kryptowert› STK … Kurs …“ auf dem Baader-Verrechnungskonto. Es fehlten Stückzahl, Bestand im Kryptokonto und Einstand.

**Nutzerentscheidungen (4. Dezember 2026):** Zielkonto ist das vorhandene Baader-Kryptokonto. Der Kryptowert wird über sein Kürzel als Instrumentkennung `ticker` geführt, nicht über eine ISIN.

**Parser 0.39.0 (Details in `PARSERAUFTRAG_STATUS.md`):**
- Handler `baader.pdf`/`kryptoabrechnung` liest Stück, Kurs, Kurswert, belastetes Konto (Geld `EXPECTED`, Valuta), Ausführungszeit, Name und Kürzel.
- Geprüft wird: Kurswert = Stück × Kurs (±0,01), Ausführungszeile = Nominale. Verkauf, Storno sowie Zeilen mit Provision, Entgelt, Zuschlag, Steuer oder Spread werden abgelehnt.
- Neues Feld `FinancialEvent.security_ticker` (nur mit Fundstelle), API 0.19, Schema 1.25.0.
- Korpus: Alle Abrechnungen mit Textebene werden gelesen. ‹n› Abrechnungen von März bis Dezember 2025 sind reine Bild-PDFs ohne Text und bleiben nicht erkannt (keine OCR im Parser).

**V10:**
- **Freigabe:** `V10_BOOKING_HANDLER_KINDS` und `TRANSACTION_DOCUMENT_KINDS` (BUY). Der Kern behandelt den Beleg wie die Baader-Wertpapierabrechnung (`BAADER_TRADE_KINDS`): nur als Zweitbeleg einer tatsächlichen Kontobuchung, nie als eigene Buchung.
- **Instrument:** nur über das Kürzel (`ticker`, Kontext `standard`); ohne Treffer oder bei mehreren Treffern bleibt der Beleg gesperrt. Eine automatische Instrumentanlage gibt es auf diesem Weg nicht. Das Kürzel wird nie als ISIN oder WKN gelesen.
- **Bestandskonto:** das einzige aktive Kryptokonto, dessen Referenzkonto das exakt belegte belastete Konto ist (Zuordnung „Referenzkonto des Depots“). Kein oder mehrere Treffer: Sperre mit Hinweis.
- **Ziel:** reine Geldbuchung (eine Position) auf dem belasteten Konto, exakter Betrag, ±10 Tage zur Valuta, und der Buchungstext nennt dieselbe Vorgangsnummer `KRY …` wie die Abrechnung. Die Zuordnung übernimmt den Buchungstag der Auszugsbuchung. Sie wird zur Kaufbuchung mit Stückposition und Tranche (Einstand = Belastung).
- **Tests:** `tests/test_baader_crypto.py` (4, synthetisch).

**Probe an einer Kopie des Arbeitsprofils:** Alle lesbaren Abrechnungen werden automatisch zugeordnet. Stück und Einstand stimmen je Buchung mit dem Auszugstext; keine zusätzliche Geldbewegung. Voraussetzung: Das Kryptokonto braucht das Baader-Verrechnungskonto als Referenzkonto. Im Arbeitsprofil ist derzeit das comdirect-Verrechnungskonto eingetragen.

**Arbeitsprofil (4. Dezember 2026):** Nach Sicherung Referenzkonto umgestellt, Instrument angelegt und alle lesbaren Abrechnungen übernommen; Ergebnis wie in der Probe, ohne Abweichung.

**Offen:**
- Stückzahl der Bildbelege: übernommen aus dem Auszugstext, siehe 4.71.
- Unabhängige Prüfung (Zweitbeleg, Tranche, Rücknahme).

### 4.71 Krypto-Kauf mit Stückzahl aus dem Baader-Kontoauszug (Parser 0.40.0 und V10 umgesetzt; Nutzerauftrag 4. Dezember 2026)

**Anlass:** Ein Teil der Kryptoabrechnungen ist reines Bild-PDF. Die Auszugsbuchung „Krypto Kauf KRY … ‹Kryptowert› STK … Kurs EUR …“ nennt Stück und Kurs aber als Text.

**Nutzerentscheidung (4. Dezember 2026):** Automatisch buchen; Einstand = Belastung; Herkunft ist der Auszugsimport.

**Parser 0.40.0:** Der Baader-Kontoauszug liefert zur Zeile zusätzlich eine gedruckte Kaufangabe (`SecurityTrade` BUY: Name, Stück, Kurs, Belastung). Nur wenn Kurs- und Kontowährung gleich sind und Stück × Kurs = Belastung (±0,01). Die Buchung bleibt `CASH_BOOKING`; kein Kürzel im Auszug.

**V10:**
- **Adapter:** Referenzen `statement_crypto_quantity` und `statement_crypto_name` am Kandidaten des Perioden-Kontoauszugs. V10 liest den Buchungstext nicht selbst.
- **Buchung (`infrastructure/statement_crypto.py`):** beim Commit des Auszugs und bei der Nachauswertung, nur eindeutig: Ziel ist die von diesem Import angelegte oder verknüpfte reine Geldbuchung; Bestandskonto ist das einzige aktive Kryptokonto mit dem belasteten Konto als Referenzkonto; Instrument ist das einzige der Anlageart `crypto` mit genau dem gedruckten Namen. Ergebnis: Kauf mit Stückposition am Buchungstag, Tranche (Einstand = Belastung, Gebühr 0, belegt durch Stück × Kurs = Belastung), Wertpapierzuordnung; Bestandsindex wird nachgezogen. Ist die Buchung schon ein Kauf, wird nur verglichen („bereits gleich“ / „abweichend“, keine Korrekturbuchung). Rücknahme des Auszugsimports entfernt die Buchung samt Stück.
- **Kryptoabrechnung danach:** Ziel ist auch ein schon aus dem Auszug gebuchter Kauf mit genau dieser Stückzahl und noch ohne Kryptoabrechnung. Sie wird reiner Zweitbeleg (Stück am Buchungstag, keine zweite Stückposition, Tranche unverändert).
- **Tests:** `tests/test_baader_crypto.py` (4 neue, synthetisch).

**Arbeitsprofil:** Nach Sicherung Nachauswertung nur der Baader-Periodenauszüge. Die bisher offenen Krypto-Käufe sind gebucht; Stück und Einstand stimmen je Buchung mit dem Buchungstext.

**Offen:** Unabhängige Prüfung (Buchung aus dem Auszug, Zweitbeleg danach, Rücknahme).

### 4.72 comdirect-Finanzreport im Zellenlayout (Parser 0.41.0; Nutzerauftrag 4. Dezember 2026)

**Anlass:** Der Finanzreport per 01.12.2026 stammt von einem neuen PDF-Erzeuger der Bank. Jede Tabellenzelle steht als eigene Textzeile. Parser 0.40.0 las daraus keine Kontozuordnung, keine Buchung und keine Depotposition (nur Informationsbeleg).

**Parser 0.41.0:** Erkennt das Zellenlayout am Kopf der Kontoübersicht; nur dann greifen die neuen Regeln:
- Kontoname, IBAN und Saldo untereinander.
- Saldodatum in eigener Zeile.
- Buchung als Buchungstag, Betrag, Valuta untereinander.
- Depotwerte vor der Bezeichnung.

Die Seitenfüße tragen das Druckdatum (Folgetag). Stichtag ist das Deckblattdatum, nur wenn der Gesamtsaldo es bestätigt. Ein Vergleich aller vorhandenen Finanzreports zeigt: Nur der neue Report liefert ein anderes Ergebnis. V10 ist unverändert, nur das Wheel ist neu gepinnt.

**Arbeitsprofil:** Nach Sicherung übernommen: 45 Buchungen, Depotstand (18 Positionen, Bestand = Vorreport + Bewegungen) und Verknüpfung der zwei November-Käufe. Tagesgeld- und Verrechnungskonto stimmen zu Anfangs- und Endsaldo mit dem Report überein.
- **Ausschüttung:** Ertragsgutschrift und Steuermitteilung der Ausschüttung vom 30.11. waren schon allein übernommen. Die Geldbuchung lautete auf den Bruttobetrag; der Report bucht netto am Folgetag. Die Vorschau hätte deshalb eine zweite Gutschrift angelegt. Beide Importe wurden zurückgenommen, der Report übernommen und die zwei Belege neu eingelesen. Sie sind jetzt Zweitbelege der Reportbuchung (netto, Steuer als Bestandteil), wie bei den früheren Monaten.

**Offen:**
- ~~V10 erkennt eine bereits gebuchte Ertragsgutschrift nicht als dieselbe Bewegung, wenn der Report sie netto und an einem Nachbartag bucht.~~ Umgesetzt mit Auftrag 4.73.
- Girokonto: Schon am 02.11.2026 liegt der V10-Saldo um ‹Betrag› unter dem Report. Die November-Buchungen stimmen in Anzahl und Summe; die Ursache liegt vor November und ist noch nicht geklärt.

### 4.73 Reportbuchung nach schon gebuchter Ertragsgutschrift (V10; Nutzerauftrag 4. Dezember 2026)

**Anlass:** Beim Report per 01.12.2026 war die Ertragsgutschrift schon allein übernommen. Sie druckt „Zu Ihren Gunsten vor Steuern“ und ist daher brutto gebucht. Der Report bucht dieselbe Ausschüttung netto am Folgetag. V10 verglich abweichende Beträge nur am selben Tag und hätte eine zweite Gutschrift angelegt.

**Regel (umgekehrte Reihenfolge zu V10-120):** Eine Reportzeile (Kontoauszugs-Geldbuchung, Gutschrift) wird Zweitbeleg einer vorhandenen Gutschrift, wenn alles gilt:
- Die Gutschrift stammt aus einer comdirect-Dividenden- oder Ertragsgutschrift, hat genau eine Geldposition auf dem Reportkonto in Reportwährung und noch keinen Kontoauszugsbeleg.
- Ihr Tag liegt höchstens zehn Tage neben der Reportzeile.
- Der Buchungstext der Reportzeile nennt den gebuchten Belegbetrag und WKN oder ISIN des zugeordneten Wertpapiers (gemeinsamer Textbeweis mit V10-120).
- Der Reportbetrag liegt höchstens 26,375 % (ein Cent Rundung) darunter und nie darüber.

Genau ein Ziel: automatische Verknüpfung. Mehrere Ziele: Prüffall.

**Übernahme:** Die Geldposition der Gutschrift übernimmt Betrag (netto) und Buchungstag der Reportzeile. Es entsteht keine zweite Position. Herkunft als Beitrag `cash_booking:<Position>` mit vorherigem und neuem Wert.

**Rücknahme:**
- Rücknahme des Reportimports oder Lösen des Zweitbelegs stellt Bruttobetrag und Tag wieder her, sofern die Position noch die Reportwerte trägt.
- Rücknahme der Gutschrift lässt die Reportbuchung mit dem Nettobetrag stehen.

**Tests:** `tests/test_income_report_after_document.py` (synthetisch): Verknüpfung, Saldo, beide Rücknahmen, anderes Wertpapier im Text, Abzug über der Grenze, netto über brutto.

**Profilprobe:** Auf einer Kopie der Sicherung vor Report Nr. 11 verknüpft der Report die Gutschrift automatisch (44 neue Buchungen statt 45, eine Verknüpfung). Die Rücknahme ergibt wieder genau den Stand der Sicherung. Im Arbeitsprofil gibt es derzeit keine Gutschrift ohne Reportbeleg, es ändert sich dort nichts.

**Offen:** Unabhängige Prüfung (Dublettenlogik und Rücknahme). Der Buchungstag der Gutschrift (Ereignis) bleibt der Belegtag; nur die Geldposition folgt dem Report.

### 4.74 Alter Saldo ohne Datum im comdirect-Altreport (Parser 0.42.0 und V10; Nutzerauftrag 4. Dezember 2026)

**Anlass:** Der Girokontosaldo lag seit Februar 2007 um ‹Betrag› unter allen Finanzreports. Die Altreports bis September 2009 drucken „Alter Saldo“ ohne Datum. Parser bis 0.41.0 setzte dafür den Reportstichtag. V10 legte den Eröffnungsbestand des frühesten Reports (Nr. 1 per 01.02.2007) deshalb auf den 02.02.2007, hinter die Januarbuchungen desselben Reports. Diese fielen dauerhaft aus dem Saldo.

**Parser 0.42.0:** Ein undatierter Alter Saldo im Altlayout liefert das Datum als unbekannt. Ein gedrucktes Saldodatum gilt. Der Neue Saldo bleibt per Reportstichtag. Vergleich aller vorhandenen Finanzreports: Nur die 33 Altreports ohne Saldodatum ändern sich, und dort nur das Datum des Alten Saldos.

**V10:** Der Alte Saldo steht vor allen Buchungen seines Abschnitts. Ohne Datum gilt er zum Vortag der frühesten Abschnittsbuchung, die Eröffnung also ab deren Tag. Ohne Abschnittsbuchungen gilt das Abschlussdatum (dort ist Alter gleich Neuer Saldo). Bei gespeicherten Vorschauen mit dem Abschlussdatum als Saldodatum, obwohl Abschnittsbuchungen an oder vor diesem Tag liegen, gilt dieselbe Regel. Migration 0063 bestimmt die Abschnittssalden je lesbarer Vorschau neu, danach Eröffnung und Bestandsindex. Die Saldenkette der Vorschau vergleicht einen undatierten Alten Saldo mit dem letzten früheren Abschluss vor dem eigenen Abschluss; eine Zeitraumlücke bleibt dort unbestimmt. Das gilt für alle Banken: Auch Auszüge anderer Parser ohne Saldodatum (z. B. ING) liefern jetzt einen Eröffnungsbestand.

**Tests:** `tests/test_report_opening_undated.py` (synthetisch: Eröffnung ab erster Abschnittsbuchung, Saldo bis Stichtag, Migration eines alten Vorschaustands); Parser `tests/unit/test_comdirect_finanzreport_474.py`.

**Profilprobe:** Auf einer Kopie des Arbeitsprofils trifft der V10-Girokontosaldo danach den Alten Saldo aller 239 Reports. Bei anderen comdirect-Konten bleiben die Salden unverändert. ING Tagesgeld und ING Extra-Konto hatten vorher keinen bekannten Saldo und haben jetzt einen. Der Tagesgeldsaldo stimmt mit allen Auszügen überein.

**Offen:** Unabhängige Prüfung (Eröffnungsbestand, Migration). Der Hinweistext der Eröffnung nennt das hergeleitete Datum als „per“-Datum.

### 4.75 Kurswährung der Depotpositionen in Reports liefern (Parser 0.43.0 und V10 umgesetzt; Nutzerauftrag 6. Dezember 2026)

**Anlass:** Das Wertpapierfenster in „Bestand“ zeigt für viele Wertpapiere „Weniger als zwei Kurse in Reports belegt“, obwohl monatliche Reportkurse vorliegen. Der Kursverlauf verwendet nur Kurse mit Kurswährung, weil er keine Kurse verschiedener Währungen (oder Prozentnotierungen) zusammenführen darf. `DepotPosition.price_currency` bleibt aber in mehreren Reportparsern unbekannt.

**Befund (Parser 0.42.0, Arbeitsprofil nur lesend):** Depotpositionen mit Kurs, aber ohne Kurswährung:

| Plugin / Handler | mit Kurs | ohne Kurswährung |
|---|---:|---:|
| `comdirect.finanzreport` / `finanzreport` | 1665 | 1665 |
| `user.ing-wertpapiere` / `jahresdepotauszug` | 499 | 499 |
| `baader.pdf` / `quartalsaufstellung` | 123 | 123 |
| `user.deka-quartalsbericht` / `quartalsbericht` | 60 | 60 |
| `baader.pdf` / `jahresdepotauszug` | 49 | 49 |
| `fnz.finvesto` / `depotauszug` | 25 | 25 |
| `user.ing-wertpapiere` / `depotuebersicht`, `baader.pdf` / `zero_depotuebersicht` | 1936 | 0 |

comdirect (`plugins/comdirect.py`, Depotpositionen des Finanzreports): Der Parser liest die Kurswährung der Positionszeile (`block["price_currency"]`) und übernimmt den Kurs nur bei „EUR“. Beim Erzeugen von `DepotPosition` gibt er `price_currency` aber nicht mit. Für die übrigen Handler ist zu prüfen, ob der Beleg die Kurswährung je Position druckt.

**Regel:**
- `price_currency` liefern, wenn der Beleg sie zur Position druckt, mit derselben Herkunft wie der Kurs.
- Druckt der Beleg keine Kurswährung, bleibt sie unbekannt. Sie wird nicht aus der Währung des Kurswerts oder der Depotwährung abgeleitet, weil Anleihen in Prozent notieren.
- Ein Kurs in Prozent oder Stückkurs in Fremdwährung wird nicht als EUR-Stückkurs geliefert.
- Bestehende Werte (Kurs, Kurswert, Kaufwert, Gewinn/Verlust) bleiben unverändert. Der Vergleich aller vorhandenen Reports darf sich nur in `price_currency` unterscheiden.

**V10:** Keine Änderung der Fachlogik geplant. Nach dem neuen Wheel prüfen, ob die Neuauswertung bereits übernommene Depotstände um die Kurswährung ergänzt (`depot_report_positions.price_currency`). Sonst ist dafür ein eigener V10-Schritt nötig (Nachtragen aus gespeicherten Vorschauen oder erneute Auswertung, mit Revision und Bestandsindex).

**Tests:** Parser: synthetische Positionszeilen je betroffenem Handler mit Kurswährung EUR, ohne Kurswährung und mit Prozentnotierung. V10: Kursverlauf eines Wertpapiers aus zwei synthetischen Reports mit Kurswährung.

**Abnahme:** Im Arbeitsprofil zeigt das Wertpapierfenster für ein comdirect-Wertpapier mit monatlichen Reports den Kursverlauf.

**Parser 0.43.0 (ParserLab-Commit 4439452):** Alle sechs Handler liefern die gedruckte Kurswährung mit der Fundstelle des Kurses; Deka aus dem Spaltenkopf „Preis je Anteil EUR“. Korpusvergleich von 278 Reportbelegen des Arbeitsprofils (lesend): Nur `price_currency` ändert sich (2496 Positionen: EUR 2467, USD 27, GBP 2), keine anderen Werte, keine Fehler. Positionen ohne gedruckte Währung oder ohne Kurs bleiben unbekannt.

**V10:** Pin 0.43.0 (`requirements-parser-local.txt`). Die Nachauswertung trug Depotstände bisher nicht nach. Jetzt ergänzt sie eine fehlende Kurswährung gespeicherter Reportpositionen bei gleichem Beleg, Reportstand, Positionskennung und Kurs; ein vorhandener Wert bleibt, die Datenrevision steigt (Zählung „Kurswährung im Depotstand nachgetragen“). Test `tests/test_baader_report_snapshot.py`.

**Offen:** Nachauswertung im Arbeitsprofil (nach Sicherung) und Nutzerprüfung des Kursverlaufs im Browser.

### 4.76 Chase Tagesgeld: Kontoauszug (Nutzerauftrag 7. Dezember 2026)

**Anlass:** Ein Chase-Kontoauszug (J.P. Morgan SE, „Kontoauszug – Chase Tagesgeld“) wird von keinem Handler erkannt. Korpus: ein Auszug (November 2026, zwei Seiten, Kontoeröffnung im Zeitraum). Werte hier und in Tests nur synthetisch.

**Layout (Textebene, PDF ohne Verschlüsselung):**
- Kopf je Seite: „Kontoauszug – Chase Tagesgeld“, „Datum: ‹TT. Monat JJJJ›“, „Zeitraum: ‹TT. Monat JJJJ› – ‹TT. Monat JJJJ›“, „IBAN: ‹IBAN›“, „BIC: CHASDEF2“. Monatsnamen ausgeschrieben.
- Übersicht Seite 1: „Startsaldo: ‹Betrag› €“, „Kontogutschriften: +‹Betrag› €“, „Kontobelastungen: -‹Betrag› €“, „Endsaldo: ‹Betrag› €“.
- „Transaktionsübersicht“ mit Spalten „Datum Beschreibung Betrag Kontostand“ (auf Folgeseiten wiederholt). Datum „‹TT›. ‹Mon.› ‹JJJJ›“ mit abgekürztem Monat. Eine Buchung beginnt mit Datum + erster Beschreibungszeile („Von ‹Name›“ bzw. „An ‹Name›“), danach „IBAN: ‹Gegenkonto›“ und optional Verwendungszweck-Zeilen; sie endet mit der Zeile „‹±Betrag› € ‹Kontostand› €“. Sonderzeilen ohne Betrag: „Kontoeröffnung“ (mit Uhrzeit), „Startsaldo ‹Betrag› €“, „Endsaldo ‹Betrag› €“. Danach Abschnitt „Zinsen“ mit Zinssätzen je Guthabenstufe (nur Information) und Fußtexte.

**Handler `chase.kontoauszug` / `kontoauszug`:**
1. Erkennung: Titel „Kontoauszug – Chase“ und Chase-Kennzeichen (BIC `CHASDEF2` oder „J.P. Morgan SE“) und Start-/Endsaldo.
2. Konto: IBAN aus dem Kopf, Bank „Chase“, Kontoart aus dem Titel (Tagesgeld → `TAGESGELD`, sonst `OTHER`), Währung EUR (Zeichen „€“), Funktion Sparen.
3. Salden: Anfangssaldo = „Startsaldo“ zum ersten Tag des Zeitraums, Endsaldo zum letzten Tag (Fundstelle Übersicht bzw. Tabellenzeile).
4. Je Buchung eine tatsächliche Geldbewegung: Buchungstag = gedrucktes Datum (Valuta unbekannt, der Auszug druckt keine), Betrag mit Vorzeichen, Gegenpartei = Name hinter „Von“/„An“, Verwendungszweck = Zeilen nach der IBAN-Zeile, Gegenkonto-IBAN im Buchungstext. Art: „Von …“/„An …“ → `TRANSFER`; „Zins…“ → `INTEREST_CREDIT`/`INTEREST_DEBIT`; „Steuer“/„Kapitalertragsteuer“/„Solidaritätszuschlag“ → `TAX_DEBIT`; sonst `CASH_BOOKING`. Fundstelle: alle Zeilen der Buchung.
5. Prüfungen (Fehler, kein Raten): laufender Kontostand je Zeile = vorheriger Stand + Betrag (`CHASE_RUNNING_BALANCE_MISMATCH`); Startsaldo + Summe = Endsaldo (`BALANCE_MISMATCH`); Summe Gutschriften/Belastungen = Übersicht; nicht auswertbare Buchungszeile → `CHASE_BOOKING_ROW_UNRECOGNIZED`. Seitenkopf, Seitenfuß und Zinsabschnitt sind keine Buchungen.

**Tests synthetisch:** zweiseitiger Auszug mit Kopf auf der Folgeseite, Kontoeröffnung, Gutschriften mit und ohne Verwendungszweck, eine Belastung „An …“, eine Zinsgutschrift; Saldenkette; abweichender laufender Kontostand; abweichende Übersicht; unbekannte Zeile; Monatskürzel (Mär./März, Mai, Juni, Sept.).

**V10 (nach Lieferung):** Pin auf die neue Version; `("chase.kontoauszug", "kontoauszug")` wie Renault/pbb als Geldbuchung (`V10_STATEMENT_AS_CASH_HANDLERS`, `STATEMENT_CASH_HANDLERS`, `V10_ADDITIONAL_HANDLERS`, `V10_BOOKING_HANDLER_KINDS`, `_is_released_booking_candidate`). Kontozuordnung über die IBAN im Kontext „chase“: Konto mit Bank „Chase“ und der IBAN anlegen (Tagesgeld als `savings`). Test mit synthetischem Auszug: Neuanlage, Saldo, inhaltsgleicher Zweitauszug nur verknüpft.

**Lieferung Parser 0.44.0 (7. Dezember 2026, lokal, nicht committet):** Handler wie oben (`plugins/chase.py`), Details in `PARSERAUFTRAG_STATUS.md` des Parserpakets. Abweichung zu Punkt 3: Der Startsaldo steht vor den Buchungen des ersten Tages und wird daher zum **Vortag** des Zeitraums ausgegeben (wie „alter Kontostand vom“ anderer Banken); mit dem ersten Tag fielen Buchungen dieses Tages in V10 aus der Saldenkette (in der Probe gefunden und korrigiert). Parsersuite 619 bestanden, Ruff sauber. Korpus: der eine echte Auszug ohne Meldung (6 Buchungen, Salden-, Laufsaldo- und Übersichtsprüfung stimmig).

**V10-Stand (7. Dezember 2026, nicht committet):** Pin 0.44.0 (`requirements-parser-local.txt`), Freigaben wie oben, Bankkontext „Chase“; `_statement_cash_events` trennt auch das Chase-Datum („06. Nov. 2026“) vom Vorgangstext. Test `tests/test_statement_cash_import.py::test_chase_statement_is_booked_once_4_76`. Probe mit dem echten Auszug in einer Wegwerfdatenbank (Konto „Chase“ mit der IBAN): 6 Geldbuchungen, Endsaldo stimmt mit dem Auszug überein. Drei gleich lautende Gutschriften desselben Tages ohne Bankreferenz meldet V10 wie bei anderen Banken als mögliche Dubletten (`POSSIBLE_DUPLICATE`); sie sind je einzeln mit „Ohne Treffer übernehmen“ zu bestätigen. **Nicht geschehen:** Import ins Arbeitsprofil (Chase-Konto anlegen), Browser-Nutzerprüfung, unabhängige Prüfung, Commit.

### 4.77 pbb direkt: Kontoauszug mit „dazugehörige IBAN“ und mehrzeiligem Buchungstext (Nutzerauftrag 7. Dezember 2026)

**Anlass:** Ein Festgeld-Kontoauszug von pbb direkt (Jahresauszug, zwei Festgeldanlagen im Dezember) wird als `user.pbb-direkt`/`kontoauszug` erkannt und ohne Meldung ausgewertet, ist in V10 aber **nicht übernehmbar**: Die Vorschau meldet je Zeile `ACCOUNT_UNASSIGNED`, obwohl ein Konto mit der IBAN existiert. Werte hier und in Tests nur synthetisch.

**Befund (Korpus: alle 30 lokalen pbb-PDFs, davon 13 Kontoauszüge Tagesgeld/Festgeld):**
1. Alle echten Kontoauszüge drucken „Kontonummer : ‹Nr› dazugehörige IBAN: ‹IBAN›“. Das Plugin erwartet nur „dazugeh. IBAN:“ (synthetischer Test). Folge: `Account.iban` bleibt unbekannt, V10 kann nicht über die IBAN zuordnen. Betrifft jeden echten pbb-Kontoauszug, nicht nur diesen.
2. Buchungstext über mehrere Zeilen: Festgeldanlage „‹TT.MM.› ‹TT.MM.› Anlage Festgeld zu ‹Satz› % vom ‹Betrag›+“ mit Folgezeile „‹TT.MM.JJJJ› bis ‹TT.MM.JJJJ›“; Überweisung „‹TT.MM.› ‹TT.MM.› Überweisung ‹Betrag›-“ mit Folgezeilen BIC, IBAN des Gegenkontos und Name. Das Plugin wertet nur die erste Zeile aus; der Verwendungszweck endet unvollständig („… zu 4.250 % vom“), Gegenpartei und Gegenkonto fehlen.

**Änderung Handler `user.pbb-direkt` / `kontoauszug`:**
1. Kontokennung: „dazugeh. IBAN:“ und „dazugehörige IBAN:“ (auch ohne Leerzeichen vor dem Doppelpunkt) liefern die IBAN.
2. Folgezeilen einer Buchung: alle Zeilen nach der Buchungszeile bis zur nächsten Buchungszeile, „Neuer Saldo“, Seitenende oder Fußtext („Der ausgewiesene Kontosaldo …“, „Übertrag“) gehören zur Buchung und zur Fundstelle.
   - Zeile nur aus BIC (8 oder 11 Zeichen) → nicht in den Verwendungszweck; Zeile mit IBAN → Gegenkonto-IBAN (im Buchungstext/Fundstelle), nicht in den Verwendungszweck; die erste Zeile danach (bei Überweisungen) → Gegenpartei.
   - Sonstige Folgezeilen → an den Verwendungszweck angehängt (Festgeld: „Anlage Festgeld zu 4.250 % vom 12.12.2023 bis 12.12.2033“).
3. Art und Betrag unverändert; Saldenprüfung unverändert. Keine Festgeldlaufzeit oder Zinssatz als eigenes Datenfeld (wäre ein eigener Auftrag).

**Tests synthetisch:** „dazugehörige IBAN“ liefert die IBAN; Festgeldanlage mit Laufzeit-Folgezeile (Zweck vollständig, zwei gleiche Anlagen am selben Tag bleiben zwei Buchungen); Überweisung mit BIC/IBAN/Name (Gegenpartei, IBAN nicht im Zweck); letzte Buchung vor „Neuer Saldo“ ohne Fußtext im Zweck; bestehende Tests unverändert grün.

**V10 (nach Lieferung):** Pin auf die neue Version, keine weitere Freigabe nötig (Handler ist als Geldbuchung angebunden). Test in `tests/test_statement_cash_import.py` mit „dazugehörige IBAN“: Kontozuordnung über die IBAN im Kontext „pbb direkt“, Neuanlage, vollständiger Zweck, Saldo. Probe mit dem echten Auszug in einer Wegwerfdatenbank.

**Lieferung Parser 0.45.0 (7. Dezember 2026, lokal, nicht committet):** wie oben; Plugin-Version 1.1. Die Parser-Konto-ID entsteht jetzt aus der IBAN statt aus der Kontonummer, daher ändern sich die Ereignis-IDs dieser Auszüge (bisher war keiner in V10 übernehmbar). Korpus 30 pbb-PDFs: nur die 13 Kontoauszüge geändert (IBAN, 2 Festgeldzwecke vollständig, 1 Überweisung mit Gegenpartei), Beträge/Arten/Salden/Meldungen gleich. Parsersuite 621 bestanden.

**V10-Stand (7. Dezember 2026, nicht committet):** Pin 0.45.0. `_statement_cash_events` stellt den Vorgangstext nicht mehr vor einen Zweck, der schon mit ihm beginnt (sonst „Anlage … vom – Anlage … vom ‹Laufzeit›“). Test `test_pbb_festgeld_statement_with_full_iban_label_is_assigned_and_booked_once_4_77`. Probe mit dem echten Auszug (Wegwerfdatenbank, Festgeldkonto mit der IBAN im Kontext „pbb direkt“): beide Anlagen dem Konto zugeordnet, Saldo zum Auszugsende stimmt. Zwei gleich lautende Anlagen desselben Tages ohne Bankreferenz meldet V10 als mögliche Dubletten; sie sind je einzeln mit „Ohne Treffer übernehmen“ zu bestätigen. **Nicht geschehen:** Import ins Arbeitsprofil, Browser-Nutzerprüfung, unabhängige Prüfung, Commit.

### 4.78 comdirect-Finanzreport: Kurs in Fremdwährung liefern (Nutzerauftrag 7. Dezember 2026)

**Anlass:** In `/neu/bestand` fehlen bei US-notierten Fonds aus dem comdirect-Depot Kurs und Kursdatum. Der Finanzreport druckt in der Positionszeile „‹Stück› ‹Kurs› USD ‹Kurswert EUR›“; seit 4.75 liefert der Parser den Kurs nur bei EUR. Der Kurswert in EUR ist belegt.

**Änderung `comdirect.finanzreport` / `finanzreport`:** Druckt die Positionszeile eine dreistellige Währung hinter dem Kurs, wird der Kurs mit dieser `price_currency` geliefert (Fundstelle wie der Kurs), auch wenn sie nicht EUR ist. Ohne gedruckte Währung bleibt es bei der bisherigen Regel (nur ein Nullkurs). Kurswert, Kaufwert und G/V bleiben EUR laut Spaltenkopf; keine Umrechnung, kein Abgleich Stück × Kurs gegen den EUR-Kurswert.

**Tests synthetisch:** USD-Position liefert Kurs 10,00 mit `price_currency` USD; EUR-Position unverändert; Korpusvergleich: nur Kurs/Kurswährung von Fremdwährungspositionen neu.

**V10:** Pin auf die neue Version; die Bestandsseite zeigt den Kurs mit Währung und das Kursdatum. Keine Kernänderung (Kurswährung wird seit 4.75 übernommen).

**Lieferung Parser 0.46.0 (7. Dezember 2026, lokal, nicht committet):** wie oben, Plugin-Version 3.1. Korpus 725 Finanzreports: geändert nur Kurs/Kurswährung von 1665 Positionen (USD 1494, CHF 108, JPY 63). Parsersuite 621 bestanden. **V10:** Pin 0.46.0. Bereits importierte Reports behalten ihren gespeicherten Stand; die Kurse erscheinen erst nach erneuter Auswertung bzw. erneutem Import der Reports. **Nicht geschehen:** Neuauswertung im Arbeitsprofil, Nutzerprüfung, Commit.

### 4.79 FNZ-Umsatzabrechnung: Devisenkurs der Ausschüttung liefern (Nutzerauftrag 7. Dezember 2026)

**Anlass:** V10 legt seit 7. Dezember 2026 für VL-Käufe (EUR) und wiederangelegte Fondserträge Tranchen an. Die Wiederanlage ist nur in Fondswährung belegt (z. B. USD); ohne EUR-Wert bleibt der FIFO-Einstand eines FNZ-Fonds mit gemischten Tranchenwährungen unbekannt, die Bestandsseite zeigt keinen Kaufkurs. Der Ausschüttungsabschnitt druckt in der Steuertabelle „Kapitalertragsteuer | Solidaritätszuschlag | Kirchensteuer | Devisenkurs | abzgl. Steuern“ den Devisenkurs der Ausschüttung (Fondswährung je EUR). Der Parser liest ihn bereits (`TAX_COMPONENTS`, Gruppe `fx`) und rechnet damit die EUR-Steuern in Fondswährung um, gibt ihn aber nicht aus.

**Änderung `fnz.finvesto` / `umsatzabrechnung`:** Hat ein `DIVIDEND` die Steuertabelle mit Devisenkurs und ist die Steuerwährung nicht EUR, erhält das Ereignis genau einen `ExchangeRate`: Basis EUR, Kurswährung = Währung der Tabelle (`currency`), `rate` = gedruckter Devisenkurs, `rate_date` unbekannt (der Beleg nennt kein Kursdatum), Fundstelle = Steuertabelle. Ohne Steuertabelle (nur „abzgl. Steuern“), bei EUR oder nicht positivem Kurs: kein Kurs. Wiederanlage, Kauf und Verkauf unverändert (Kauf und Verkauf tragen ihren Kurs weiter im Trade).

**Tests synthetisch:** USD-Ausschüttung mit Steuertabelle liefert EUR/USD mit dem gedruckten Kurs und Fundstelle; Ausschüttung ohne Steuertabelle liefert keinen Kurs; Steuerkomponenten unverändert.

**V10:** Pin auf die neue Version. Die Tranche der Wiederanlage nimmt den EUR-Wert „Wiederanlagebetrag ÷ Devisenkurs der Ausschüttung“, auf Cent gerundet (kaufmännisch, wie die Steuerkomponenten des Parsers); Kurs und Währungspaar müssen zur Wiederanlagewährung passen. Ohne Kurs bleibt die Tranche in Fondswährung. Bestehende Profile brauchen eine Neuauswertung der FNZ-Belege.

**Lieferung Parser 0.47.0 (7. Dezember 2026, lokal, nicht committet):** wie oben, Plugin-Version 2.2, Parsersuite 622 bestanden. **V10:** Pin 0.47.0, `SQLiteStore._reinvestment_in_eur`, Test `test_reinvestment_with_printed_distribution_rate_gets_eur_lot`. **Probe** (89 echte FNZ-Umsatzabrechnungen, Scratch-Datenbank): nur 3 von 20 Wiederanlagen haben einen gedruckten Devisenkurs (Ausschüttungen mit Steuerabzug) und erhalten eine EUR-Tranche; 17 bleiben in USD, der FIFO-Einstand des Fonds bleibt deshalb unbekannt. Wiederanlagen ohne gedruckten Kurs: EZB-Referenzkurs am Kursdatum (Nutzerentscheidung 7. Dezember 2026, V10-seitig, siehe TASKS.md). **Offen:** Neuauswertung im Arbeitsprofil, Nutzerprüfung, Commit.

### 4.80 FNZ: Umsätze im Quartalsdepotauszug und Anteilsverkauf zur Entgeltbelastung (Nutzerauftrag 8. Dezember 2026)

**Anlass:** Der Reportabgleich des FNZ-Depots zeigt an fast jedem Quartalsstichtag Abweichungen. Ursachen: (1) Ein Quartalsdepotauszug weist vor dem Bestandsabschnitt die Umsätze seit der letzten Umsatzabrechnung aus (gleicher Aufbau: „Kauf … mit Kursdatum … in Depotposition“, Referenz, Wertpapierzeile, Zahlungsbetrag); diese Umsätze stehen in keiner Umsatzabrechnung, der Parser las aus dem Depotauszug nur den Bestand. (2) Der Anteilsverkauf zur Begleichung von Entgelten („Entgeltbelastung Verkauf … mit Kursdatum … aus Depotposition“, negative Anteilszahl, Zahlungsbetrag 0,00) wurde seit 4.64 nur als Hinweis `FNZ_FEE_SALE_UNSUPPORTED` gemeldet. (3) Die Fondsliquidation („Fondsliquidation Verkauf Gesamtbestand …“) steht nur im Depotauszug; der Erlös steht unter „Abwicklung über IBAN | Institut | Zahlungsbetrag“, die Steuertabelle hat keine Devisenkursspalte.

**Änderung `fnz.finvesto`:** `depotauszug` liefert zusätzlich die Umsätze vor dem ersten Bestandsabschnitt (gleiche Regeln wie `umsatzabrechnung`; Ereignis-ID aus Depot, Referenz, Art und ISIN, also identisch, falls derselbe Umsatz auch in einer Umsatzabrechnung steht). Ein unlesbarer Umsatz im Depotauszug ergibt `FNZ_STATEMENT_TRANSACTION_UNREADABLE` (ERROR) und keine Umsätze, der Bestand bleibt. Anteilsverkauf zur Entgeltbelastung = `SELL` mit Stückabgang, Bruttobetrag = Betrag der Wertpapierzeile, Entgelt aus „Belastete Entgelte abzgl. Entgelte Summe“ als `FeeEvent` (`custody`/`vl_contract_fee` bei „VL-Vertragsentgelt“, sonst `account_fee`, im Zahlungsbetrag enthalten), keine Geldbewegung bei Zahlungsbetrag 0,00; Hinweis `FNZ_FEE_SALE_UNSUPPORTED` entfällt. Fondsliquidation = `SELL`; Zahlungsbetrag auch aus „Abwicklung über IBAN“ (IBAN als `account_ref` der erwarteten Gutschrift); Steuertabelle ohne Devisenkurs in EUR. Negative Anteilszahl bei Abgängen wird als Betrag gelesen.

**Tests synthetisch:** Entgeltverkauf (Stückabgang, Entgelt, keine Geldbewegung, Validierung ohne Befund), Entgeltsumme passt nicht → Abbruch, Entgeltverkauf einzeilig neben Käufen; Depotauszug mit Kauf; Liquidation mit IBAN-Gutschrift und EUR-Steuern; unlesbarer Umsatz behält den Bestand.

**Lieferung Parser 0.48.0 (8. Dezember 2026, lokal):** Plugin-Version 2.3, Parsersuite 625 bestanden. Korpus 151 echte FNZ-PDFs ohne Abbruch: 10 Käufe und 1 Fondsliquidation aus Quartalsdepotauszügen, 9 Entgeltverkäufe in 8 Umsatzabrechnungen. **V10:** Pin 0.48.0; `depotauszug` in `V10_BOOKING_HANDLER_KINDS` und den Tranchen-/Verkaufslisten; jeder FNZ-Verkauf nur als Stückabgang (die Gutschrift bucht der Konto-flex-Auszug; Nutzerentscheidung 8. Dezember 2026, gilt auch für die Umsatzabrechnung), Entgeltverkauf ohne Geldposition; FIFO-Erlös ohne Gutschrift = belegter Bruttobetrag (`_printed_sale_proceeds`). Tests in `tests/test_fnz_vl_import.py`.

### 4.82 Baader-Dividendenabrechnung: Bruttobetrag liefern (Nutzerauftrag 8. Dezember 2026)

**Anlass:** In der Ertragsübersicht (`/income`, Seite eines Wertpapiers „Erträge je Jahr“) ist für alle Baader-Dividenden der Bruttobetrag „unbekannt“; im Arbeitsprofil 55 Dividenden von 11/2023 bis 11/2026. Die „Dividendenabrechnung“ (`baader.pdf` / `dividende`, Plugin 2.0) druckt „Bruttobetrag ‹Währung› ‹Betrag›“, bei Fremdwährung „Umrechnungskurs ‹Kurs› ‹EUR/Währung›“ und zusätzlich „Bruttobetrag EUR ‹Betrag›“; danach Steuern und die Gutschrift. Der Parser liefert `gross_income = UNKNOWN`; er liest nur Steuern, Gutschrift und auf Seite 2 die „Bemessungsgrundlage zur Kapitalertragsteuer“ (`taxable_basis`). V10 setzt die Bemessungsgrundlage nicht mit dem Bruttoertrag gleich und rechnet ihn nicht aus Gutschrift + Steuern zurück.

**Änderung `baader.pdf` / `dividende`:** `gross_income` = gedruckter „Bruttobetrag EUR“ mit Währung EUR und eigener Fundstelle. Druckt der Beleg nur einen Bruttobetrag (EUR-Ausschüttung), gilt dieser. Ist kein Bruttobetrag in EUR gedruckt (nur Fremdwährung), bleibt `gross_income` unbekannt; keine Umrechnung im Parser. Der gedruckte Umrechnungskurs wird, falls noch nicht geliefert, als `ExchangeRate` (Basis EUR, Kurswährung = Ausschüttungswährung, Kursdatum unbekannt außer ausdrücklich gedruckt) ausgegeben. Kontrolle: Bruttobetrag EUR − Steuern = Gutschrift; bei Abweichung Hinweis (WARNING) und `gross_income` trotzdem laut Beleg. Storno und Kapitalmaßnahmen (4.61) unverändert.

**Tests synthetisch:** USD-Dividende mit „Bruttobetrag USD“, Umrechnungskurs und „Bruttobetrag EUR“ → `gross_income` EUR mit Fundstelle, Kurs EUR/USD; EUR-Dividende mit einem Bruttobetrag; Beleg ohne Bruttobetrag EUR → unbekannt; Kontrollrechnung mit Abweichung → Hinweis. Korpusvergleich der echten Baader-Dividenden: geändert nur `gross_income` (und gegebenenfalls Kurs).

**V10:** Pin auf die neue Version. Prüfen, ob die Nachauswertung eine leere Komponente `other`/`gross_income` an gebuchten Dividenden füllt; falls nicht, gezielt ergänzen (nur leere Werte, abweichender bekannter Wert bleibt und wird gezählt). Danach Nachauswertung im Arbeitsprofil; Ertragsübersicht zeigt Brutto für das Baader-Depot.

**Lieferung Parser 0.50.0 (8. Dezember 2026, lokal):** Plugin-Version 2.1, wie oben. Eine steuerfreie Dividende mit Bruttobetrag erhält ein Steuerereignis ohne Komponenten (`actually_withheld_tax` unbekannt). Korpus 509 Baader-Belege: geändert nur 57 Dividenden (42 mit Umrechnungskurs), 3 Stornos unverändert, kein Kontrollhinweis. Parsersuite 632 bestanden. **V10:** Pin 0.50.0; keine Kernänderung nötig, die Nachauswertung füllt die leere Komponente `gross_income` (Zähler „Steuerdetails ergänzt“). Test `tests/test_baader_statement.py` (+1).

### 4.83 ING-Depotübersicht (CSV): nachträglich gespeicherte Exporte (Nutzerentscheidung 8. Dezember 2026)

**Anlass:** Vier ING-Depotübersichten im Arbeitsprofil sind nicht übernommen (Importe abgebrochen); im Bestandsverlauf fehlen dadurch vier Stände. Drei Ursachen:

1. **Tabellenkalkulation, Spalten verschoben (zwei Exporte, Ende 2021):** Die Datei wurde nachträglich gespeichert. Titel-, Kunden- und Datenzeilen sind an Leerzeichen in zusätzliche Spalten zerfallen (`Depotbewertung,vom,‹JJJJ-MM-TT› 00:00:00,‹hh:mm:ss›`; Wertpapiername über 2–5 Spalten verteilt; „NA“ im Namen als leere Zelle gelesen), am Zeilenende stehen zusätzliche leere Spalten; Kursdatum als `‹JJJJ-MM-TT› 00:00:00`, Prozentwerte mit Gleitkommarest. Kopfzeile, ISIN, Stück, Beträge und Währungen sind vollständig. Bisher `ING_CSV_LAYOUT_UNBEKANNT` (Fehler, 4.35: keine Rekonstruktion).
2. **Gesamtwert weicht ab (ein Export, Frühjahr 2022):** Kurswertsumme der Positionen ist um ‹Betrag› höher als der gedruckte Depot-Gesamtwert; Einstandssumme und G/V-Summe stimmen exakt (Kurswertsumme = Einstand + G/V). Bisher `ING_CSV_SUMME_ABWEICHEND`, Vollständigkeit unbekannt – **keine Parseränderung** (siehe V10).
3. **Zusatzzeile (ein Export, Anfang 2024):** Nach der Gesamtwertzeile steht eine nachträglich eingefügte Zeile, die außer leeren Zellen nur eine Zahl enthält (keine Bankzeile). Summen der Positionen stimmen exakt mit dem Gesamtwert. Bisher `ING_CSV_ZEILE_UNERKANNT`, Vollständigkeit unbekannt. Kursdatum als Tabellenkalkulations-Seriennummer bleibt nach 4.35 unbekannt.

**Änderung `ing` / `depotuebersicht` (ersetzt für Fall 1 die Festlegung „keine Rekonstruktion“ aus 4.35):**

- **Fall 1 – Zeilen über ISIN und Einheit lesen.** Weicht der Aufbau ab, die Kopfzeile ist aber die bekannte 17-spaltige Exportkopfzeile, liest der Handler jede Datenzeile so: erste Zelle eine gültige ISIN; die Einheit `Stück` (bzw. die bekannte Einheitenspalte) kommt genau einmal vor; die Zelle davor ist die Stückzahl; ab der Einheit folgen die 13 bekannten Spalten in Exportreihenfolge (Einstandskurs … Gewinn/Verlust %), danach nur leere Zellen. Die Zellen zwischen ISIN und Stückzahl sind der zerfallene Name: **nicht als Wertpapiername übernehmen** (unbekannt; Stammdaten über die ISIN), Fundstelle bleibt die Originalzeile. Titelzeile: `Depotbewertung`/`Depotübersicht` + `vom` + Datum (ISO oder deutsch) + optional Uhrzeit, über Zellen verteilt; Depotnummer wie bisher. Gesamtwertzeile analog (`Depot-Gesamtwert` genau einmal, danach die bekannten Spalten). Ist eine Zeile so nicht eindeutig lesbar → wie bisher `ING_CSV_LAYOUT_UNBEKANNT`, keine Werte (kein Teilbestand). Gelesene Datei: Hinweis `ING_CSV_SPALTEN_REKONSTRUIERT` (WARNING) mit Fundstelle Kopfzeile. Vollständigkeit nur nach der bestehenden Summenregel (Kurswertsumme = Gesamtwert, Einstand passend, keine unerkannte Zeile).
- **Fall 3 – Zusatzzeilen nach der Gesamtwertzeile:** Zeilen **nach** der einzigen Gesamtwertzeile, die nur leere Zellen und Zahlen enthalten (keine ISIN, kein Text), werden übergangen, je Zeile Hinweis `ING_CSV_ZUSATZZEILE_IGNORIERT` (INFO, Fundstelle Originalzeile). Sie zählen nicht als unerkannte Zeile. Steht eine solche Zeile vor oder zwischen Positionen oder enthält sie Text, bleibt sie `ING_CSV_ZEILE_UNERKANNT`.
- Fall 2 unverändert.

**Tests synthetisch:** (a) Export mit an Leerzeichen zerfallenen Namen, leerer Namenszelle, Zusatzspalten am Ende, ISO-Datum mit Uhrzeit → alle Positionen mit Stück/Beträgen, Name unbekannt, Hinweis, vollständig bei passender Summe; (b) dieselbe Datei mit einer Zeile ohne eindeutige Einheit → Fehler, keine Werte; (c) Zahlen-Zusatzzeile nach dem Gesamtwert → übergangen, vollständig; (d) Zusatzzeile mit Text oder vor dem Gesamtwert → unerkannt wie bisher. Korpusvergleich aller ING-CSV-Exporte: geändert nur die betroffenen Dateien.

**V10:** Pin auf die neue Version. Die beiden Exporte von Ende 2021 und den von Anfang 2024 im Arbeitsprofil neu einlesen und übernehmen. **Fall 2 (Nutzerentscheidung):** den Export vom Frühjahr 2022 ohne Parseränderung übernehmen; Vollständigkeit bleibt unbekannt (im Export fehlende Positionen gelten nicht als 0), Hinweis bleibt sichtbar. Danach Bestandsverlauf der ING prüfen (Abweichungen je Position an den neuen Stichtagen).

**Lieferung Parser 0.51.0 (8. Dezember 2026):** Fall 1 und 3 umgesetzt wie beschrieben; Parsersuite 638 bestanden. Korpus: geändert nur der Export von Ende Oktober 2021 und der von Anfang 2024 (beide vollständig). Der zweite Export von Ende 2021 bleibt abgelehnt: dort wurden zusätzlich Dezimalkommas zu Spaltentrennern, die Werte sind nicht eindeutig lesbar. **V10:** Pin 0.51.0; beide lesbaren Exporte im Arbeitsprofil übernommen, keine Abweichung je Position an den neuen Stichtagen und den Folgereports. **Fall 2 nicht übernehmbar:** V10 erlaubt für einen Bestandsstand mit unbelegter Vollständigkeit nur „Ignorieren“ (keine Übernahme als unvollständig); die Vorschau wurde verworfen, der Beleg bleibt gespeichert. Eine Übernahme unvollständiger Bestandsstände wäre eine eigene Kernänderung.

### 4.84 Textvorbereitung: Anteil an Private-Use-Zeichen bewerten (spätere Aufgabe; Nutzerauftrag 14. Dezember 2026)

**Status:** umgesetzt mit Parser 0.70.4 (24. Dezember 2026). Schwelle 5 % und mindestens drei Zeichen, damit eine kurze Zeile mit einem Symbol nutzbar bleibt. Korpus: 2.987 PDFs, 52 Seiten mit solchen Zeichen, höchster Seitenanteil unter 1 %; keine Einstufung geändert. 115 AES-verschlüsselte PDFs waren im Messlauf nicht lesbar.

**Anlass:** Manche eingebetteten Schriften legen ihre Glyphen im Unicode-Bereich für private Nutzung ab (U+E000–U+F8FF). Der Beleg sieht am Bildschirm normal aus, die Textebene liefert aber nur Platzhalterzeichen. `extraction/preparation.py` (Textvorbereitung 7.3.4) erfasst solche Zeichen heute nur pauschal über `UNPRINTABLE_CHARACTER_DENSITY` (bereits ein Zeichen → `SUSPICIOUS`) und unterscheidet nicht zwischen einem einzelnen Symbol und einer weitgehend unlesbaren Seite.

**Änderung (`extraction/preparation.py`, `_diagnose` und `_quality`):**

- Private-Use-Zeichen (U+E000–U+F8FF) je Seite bzw. Zeile zählen und ins Verhältnis zu den sichtbaren Zeichen (ohne Leerraum) setzen.
- Anteil unter der Schwelle → Hinweis `PRIVATE_USE_GLYPH` (Stufe höchstens `SUSPICIOUS` wie bisher).
- Anteil ab der Schwelle (Startwert 5 %, per Korpuslauf festlegen) → `PRIVATE_USE_GLYPH_DENSITY`; diese Meldung zählt zu den schweren Diagnosen → `UNRELIABLE`, damit greift der bestehende PDFium-Rückfall; V10 übernimmt aus unzuverlässigem Text nichts automatisch.
- Keine Ersetzung oder Entfernung von Zeichen; Geschäftswerte bleiben unverändert (Grundsatz von `_normalize`).
- Textvorbereitung 7.3.4 → 7.3.5.

**Bewusst nicht Teil dieser Aufgabe:** `ftfy`-Reparatur (höchstens später als reine Diagnose), Vokal-/Wörterbuchprüfung (Fehlalarme bei IBAN/ISIN/WKN/Referenzen), OCR (P9: Nutzerentscheidung 14. Dezember 2026 „keine OCR“; nur mit eigener Entscheidung und dann als prüfpflichtige Quelle).

**Tests synthetisch:** (a) Seite mit einem einzelnen Private-Use-Symbol → höchstens `SUSPICIOUS`, Hinweis `PRIVATE_USE_GLYPH`; (b) Seite überwiegend aus Private-Use-Zeichen → `UNRELIABLE`, Rückfall wird versucht; (c) saubere Seite → `OK`, unverändert.

**Abnahme:** Korpusvergleich über alle Originalbelege ohne Verschlechterung; jede Seite, die neu `UNRELIABLE` wird, einzeln begründen (nur Kennzahlen und maskierte Muster). Umfang geschätzt: etwa 10 Zeilen Code, 25–30 Zeilen Tests. **V10:** Pin auf die neue Version, keine Kernänderung erwartet.

## 5. Arbeitsphase B: einzeln ausgewählte V10-31-Formate

Nach Auswahl eines konkreten Kandidaten:

1. Dokumenttyp, Layoutvariante, erwartete Ereignisse und bekannte Abgrenzungen im Parser dokumentieren.
2. Den bestehenden Handler und die vorhandenen generischen Extraktoren verwenden. Keine bank-/layoutspezifischen Fallback-Ketten ohne belegte Notwendigkeit.
3. Nur die ausgewählte Variante implementieren und im Registry-/Capability-Vertrag gezielt aufführen.
4. Bei nicht unterstützten oder mehrdeutigen Layouts einen klaren Status/Hinweis liefern; nicht mit Teilwerten ein vollständiges Ereignis vortäuschen.
5. Für jeden neuen unterstützten Ereignistyp Feldherkunft und Bedeutung dokumentieren, einschließlich Geldbewegung gegenüber Gebühren-/Steuerdetails, damit V10 keine Details als zusätzliche Bestandsbewegung missversteht.

Eine Formatfreigabe ist jeweils auf die nachgewiesene Layoutvariante beschränkt. Andere Dateien derselben Bank oder desselben Dokumenttitels gelten dadurch nicht automatisch als unterstützt.

### 5.1 Folgeauftrag nach Abschluss der offenen V10-Kernaufgaben: ING, Baader, Deka und FNZ

#### Nachprüfung am Ordner „Bankdokumente“ (14. Dezember 2026)

Die Korpusbefunde vom 13. November 2026 (unten, Parser 0.10.7/0.10.8) sind mit Parser 0.63.0 neu geprüft. 3.375 PDFs aller
Banken, keine Archive mehr, 0 Parse-Fehler, 3 ohne Erkennung (mit 0.64.0 erkannt). Ergebnis je Bank in `TASKS.md` bei
V10-134 bis V10-137 und im Abschnitt „Bankdokumente-Ordnerprüfung (14.12.2026)“ (P1–P9). Umgesetzt in 0.64.0: Jahressummen
der Renault- (ab 2020) und Bank-of-Scotland-Steuerbescheinigung, zwei Titelvarianten (ING, Baader). Offene Parserlücken:
comdirect-Jahressteuerbescheinigung in Spaltenlage (P6, braucht Wortkoordinaten), comdirect-Fusionsspitzenverkauf (P7),
Steuern der Wahldividende (P8), Kryptoabrechnungen ohne Textebene (P9, OCR).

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
