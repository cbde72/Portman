# V10-31 – Formatauswahl und Integrationsbefund

**Prüfdatum:** 9. November 2026
**Arbeitsbereich:** ausschließlich Portman V10
**Ergebnis:** Bestandsaufnahme abgeschlossen; vor Freigabe eines neuen Belegtyps ist eine fachliche Entscheidung erforderlich.

## Befund zur Parserbindung

`requirements-parser.txt` bindet weiterhin den Remote-Parser `0.7.0` am Commit `074c3404d08e082c5f9b2a987ed302cfcf929f13`. Für die lokale V10-Integration ist `requirements-parser-local.txt` jetzt auf das ParserLab-Wheel `0.8.1` (API `0.7`, Schema `1.7.0`) gepinnt und in `.venv` installiert. Wheel-SHA-256: `ba4879b3897df93568de01fbe93e76f8d3d52acfe96d857829668565ec068ece`. Die nachfolgende Laufzeitübersicht beschreibt den lokal installierten Prüfkandidaten; der Remote-Pin bleibt unverändert, bis der Quellcommit des Wheels veröffentlicht und verifiziert ist.

## Kandidaten

| Dokumenttyp | Beleglage im installierten Parser | V10-seitiger Blocker | Eignung |
|---|---|---|---|
| **Bank of Scotland Tages-/Festgeld-Kontoauszug** (`user.bank-of-scotland-kontoauszug/kontoauszug`) | Vorhandene synthetische Parserprüfungen decken Kontokennung, tatsächliche Geldbewegungen, Anfangs-/Endsaldoabgleich, Gebühren-/Steuerdetails, Mehrseitigkeit und deterministischen Wiederholungslauf ab. | Ereignisse haben keine erkannte Einzel-Bankreferenz. V10 verlangt diese derzeit für sichere Buchungsübernahme und erlaubt `accept_unmatched` nur für comdirect-Finanzreportzeilen. Ohne eigene, ausdrücklich beschlossene manuelle Übernahme bleibt die Buchung blockiert. | **Beste Option für echte Kontobuchungen**, sofern eine ausdrückliche, zeilenweise Annahme ohne Referenz gewünscht ist. Keine automatische Dublettenverknüpfung zulassen. |
| **Baader Wertpapierabrechnung** (`baader.pdf/wertpapierabrechnung`) | Synthetische Prüffälle decken Kauf/Verkauf, ISIN/WKN, Stückzahl, Kurswert, Gebühren/Steuern, Valuta, Referenz, Vorzeichen, Stornoabweisung und stabile Vorgangsidentität ab. | Die Geldbewegung ist `EXPECTED`, also erwartetes Settlement und keine nachgewiesene Kontobuchung. V10 darf sie nicht als tatsächliche Geldbewegung buchen. Nutzbar wäre sie als zusätzlicher Beleg zu einer tatsächlichen Bank-/Finanzreportbuchung; diese Verknüpfung ist in V10 derzeit nur für ausgewählte comdirect-Berichte/-Einzelbelege implementiert. | **Beste Option für Zweitbelege zu Wertpapierkäufen/-verkäufen**, wenn die V10-Verknüpfung auf Baader erweitert werden soll. Kein eigenständiger Cash-Import. |
| **ING Dividendengutschrift** (`user.ing-wertpapiere/dividendengutschrift`) | Synthetischer Prüffall enthält Nettogutschrift, Steuerbasis, Ausschüttungsdaten und Wiederanlagehinweis. Die vom Beleg abgeleitete Geldbewegung wird als `EXPECTED` geliefert. | Erwartetes statt tatsächliches Settlement; daher keine alleinige Kontobuchung. Erweiterte Belegverknüpfung wäre nötig. | Niedrigerer Startwert als Baader, sofern ein kompletter Nachweis mit realem Kontobeleg noch fehlt. |
| **FNZ Umsatzabrechnung** (`fnz.finvesto/umsatzabrechnung`) | Synthetische Beispiele prüfen Ereignisarten und Gebühren; Bewegungen sind `EXPECTED`, dem Geldkonto nicht sicher zugeordnet. | Kein belegter tatsächlicher Kontoumsatz und kein eindeutiges Geldkonto; eigenständige Buchung wäre falsch. | Zurückstellen; allenfalls später als Zweitbeleg oder für ausdrücklich nicht buchende Vorschau. |

## Laufzeit- und Umfangsgrenze

Die installierte Registry hat konkrete Pluginimplementierungen für comdirect, Baader, Deka, ING, FNZ/finvesto und Bank of Scotland. Der V10-Adapter lässt die ausführbaren Handler von Baader, Deka, ING und FNZ/finvesto nun ebenfalls bis zur Vorschauerzeugung zu. Das ist keine Buchungsfreigabe: Nur die in `V10_BOOKING_HANDLER_KINDS` aufgeführten Kombinationen können als Buchung übernommen werden; alle übrigen Vorgangstypen bleiben prüfpflichtig. Eine Registry-Metadatenfreigabe allein ist keine V10-Importfreigabe.

Die Prüfaussage zur Parserqualität basiert hier auf den vorhandenen synthetischen Parserfällen und der konkreten DTO-Bedeutung. Es wurden in diesem Schritt keine echten Bank-/Depotbelege ausgewertet. Ein positives Ergebnis für synthetische Formate bestätigt nicht jedes historische Layout.

## Entscheidung und V10-31-Umfang

**Nutzerentscheidung vom 9. November 2026:** Baader als Zweitbeleg. Bank of Scotland bleibt zurückgestellt.

Die V10-Integration ist auf `baader.pdf/wertpapierabrechnung` für `BUY` und `SELL` beschränkt. Eine Baader-Abrechnung darf ausschließlich mit ausdrücklicher `link`-Entscheidung an eine bereits vorhandene Kauf-/Verkaufsbuchung angehängt werden. Ziel und Beleg müssen dieselbe tatsächliche Geldposition (Konto, Währung, Betrag und Valuta) sowie dieselbe bereits vorhandene Stückposition (Depot, Instrument, Stückzahl und Handelstag) enthalten. Die Zielbuchung muss einen passenden comdirect-Kauf-/Verkaufsbeleg oder bereits verknüpften Baader-Beleg besitzen.

Damit erzeugt die Baader-Abrechnung weder eine zweite Geldbewegung noch eine neue Stückposition oder ein neues Instrument. Erwartete Baader-Settlementdaten allein sind kein Nachweis einer Kontobuchung. Abweichende Gebühren-/Steuerwerte werden als Konflikt abgewiesen; übereinstimmende Angaben können als ergänzender Beleg verknüpft werden. Eine abweichende Baader-Referenz ersetzt nicht die Referenz der vorhandenen Buchung.

Die Implementierung ist auf V10-Dateien begrenzt. Am 9. November 2026 bestanden zwei synthetische V10-Integrationstests mit dem installierten Parser-Wheel: gültige Baaderabrechnung wird erst nach ausdrücklicher Zielauswahl als Zweitbeleg übernommen und erzeugt weder ein zweites Event noch zusätzliche Positionen; ein Versuch, sie als neue Buchung zu committen, wird mit `UNSUPPORTED_DOCUMENT` abgewiesen. Automatische Kernprüfung ist damit erfolgt; manuelle Nutzerprüfung steht aus, daher ist V10-31 noch nicht abgenommen. Die lokale `.venv` verwendet Parser `0.8.1`; der portable Remote-Pin in `requirements-parser.txt` bleibt `0.7.0`, bis der Quellcommit dieses Wheels veröffentlicht und verifiziert ist.
