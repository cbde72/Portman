# Recherche: Kursdatenquellen für PortmanNL

Stand: 03.12.2026. Preise, Quoten und Lizenzen ändern sich; vor Produktivbetrieb sind die verlinkten Anbieterbedingungen erneut zu prüfen. Dies ist eine technische Vorentscheidung für einen privaten Heimnetzserver, keine Rechtsberatung.

## Empfehlung

- **Primär für privaten Prototyp: Yahoo Finance Chart-Feed**, für tägliche historische und zuletzt verfügbare Kurse, sofern die Symbole an der benötigten Börse funktionieren. Portfolio Performance dokumentiert den JSON-Chart-Endpunkt und bezeichnet Yahoo zusammen mit Portfolio Report als derzeit praktikable Quelle. Es gibt keine belastbare öffentliche API-Zusage: Yahoo behält sich Limits und Abschaltung vor; Bedingungen beschränken Weitergabe und Datenspeicherung. Daher nur als austauschbarer Adapter und nur nach Prüfung der privaten Nutzungsrechte einsetzen, keine Kurse an Dritte ausliefern.
- **Ersatzquelle: Portfolio Performance (integriert)** für unterstützte deutsche/europäische und US-Märkte. Laut PP-Handbuch sind mehr als 20 europäische Märkte und große US-Börsen abgedeckt; Nutzung erfordert eine verifizierte PP-ID, erneute Anmeldung ungefähr alle drei Monate. Verzögerte aktuelle Kurse sind dort an ein kostenpflichtiges Abo gebunden und derzeit auf US-Wertpapiere beschränkt. Keine stabile öffentliche Server-API dokumentiert; deshalb zunächst nur manuelle/PP-interne Rückfallebene, nicht automatisiert scrapen.
- **Für rechtssichere, reproduzierbare Servernutzung: kostenpflichtigen Datenvertrag evaluieren**, insbesondere EODHD oder Twelve Data, bevor Daten dauerhaft in SQLite gespeichert oder über die Heimnetz-API ausgeliefert werden. Kostenlose Kontingente sind kein hinreichender Speicher-/Weitergabevertrag.
- **Keine kostenlose Echtzeitabdeckung annehmen.** Kurse im ersten Schritt als Tages-/Schlusskurse bzw. verzögert kennzeichnen; Kurszeit, Abrufzeit, Börsenzeitzone, Provider und Adjustierungsart getrennt speichern.

## Anbieterübersicht

| Quelle | Abdeckung / Daten | Kontingent, Zugang und Grenzen | Bewertung |
|---|---|---|---|
| Portfolio Performance (integriert) | >20 europäische Märkte und große US-Börsen; historische Kurse; verzögerte aktuelle US-Kurse laut Handbuch nur mit Premium-Abo. | Verifizierte PP-ID und Session-Auffrischung etwa alle 3 Monate; kein dokumentiertes öffentliches Server-API-SLA. | Gute manuelle Rückfallebene für PP-Nutzer, keine bevorzugte automatisierte Serverquelle. |
| Yahoo Finance | Breite Aktien-/ETF-Abdeckung; Chart-JSON mit Kursen, Volumen und teils Adjusted Close. Dividenden/Kapitalmaßnahmen symbol- und endpointabhängig validieren. | Kein verlässliches offizielles allgemeines Finance-API-Tarifblatt; Bedingungen erlauben Limits nach Ermessen und Änderung/Abschaltung. Weitergabe und Speicherung nicht pauschal erlaubt. | Praktischer privater Prototyp, aber fragil; keine Freigabe für dauerhafte Archivierung oder mehrere Heimnetz-Nutzer unterstellen. |
| Alpha Vantage | Aktien/ETF-Symbole je Abdeckung; Daily raw kostenlos kompakt (100 Kurse), Weekly/Monthly Adjusted mit bis zu 25+ Jahren, Dividenden und Splits. Daily full, Daily Adjusted, Echtzeit/15-Minuten-US- und Intraday-Daten sind Premium. | API-Key; kostenlos 25 Requests/Tag. | Als kontinuierliche Ergänzungsquelle geeignet, wenn die 49 ISINs über Tagespakete rotiert werden. |
| EOD Historical Data (EODHD) | Implementierter Adapter für ISIN-Suche, EOD-Kurse/Adjusted Close, verzögerte Notierung, Dividenden, Splits, News, Sentiment und Nachrichten-Wortgewichte; Wochen/Monate aus Tageskursen aggregiert. Free-EOD-Historie ein Jahr. | API-Key; Free 20 API Calls/Tag; News/Sentiment/Wortgewichte je 10 Calls pro Wertpapier und Abruf. Fundamentals, Intraday-Historie und technische Indikatoren nicht im Free-Tarif. | Im lokalen Server auswählbar; Daten bleiben innerhalb des Tagesbudgets und historische Abrufe werden inkrementell fortgesetzt. Nutzungsrechte für Speicherung/Heimnetz-Anzeige prüfen. |
| Finnhub | US-Daten in Echtzeit, LSE 15 Minuten verzögert, internationale Märkte EOD laut Anbieter; Aktien, ETFs/Fonds, Dividendenhistorie wird beworben. | API-Key und plan-/marktbezogene Entitlements; ein pauschales kostenloses Kontingent wurde in den geprüften Primärquellen nicht verifiziert. Exchange-Lizenzen beachten. | Interessant für Dividenden und US-Daten; erst nach Symbol-Stichprobe/Lizenzklärung als EU-Quelle wählen. |
| Leeway / PWP Leeway UG | PP führt Leeway als Kursprovider; Leeway sagt, Preis- und Stammdaten kommen von einem externen Dienstleister. | Öffentliche geprüfte Angaben reichen nicht aus, um API-Zugang, Limits, Historientiefe, Dividendenumfang oder Speicher-/Weitergaberechte zu bestätigen. | Nicht auswählen, bevor schriftliche Auskunft zu API und Datenrechten vorliegt. |
| Twelve Data | Globales Aktien-/ETF-Angebot; Free Basic enthält US-Aktien/ETFs in Echtzeit, FX/Krypto, Referenzdaten; internationale Börsen je höherem Tarif. | Basic kostenlos: 8 API-Credits/Minute bzw. 800/Tag, 8 WebSocket-Testcredits. Basic nicht kommerziell; Individualpläne nur privat/interne Nutzung. Externe Anzeige benötigt Business-Lizenz. | Technisch attraktiver Adapter, aber Free-Konto reicht nicht für externe Heimnetz-Clients oder dauerhafte Nutzung ohne Lizenzprüfung. |
| Stooq | Kostenlos erreichbare Kursseiten/CSV werden häufig genutzt; Börsen-/ETF-Abdeckung und Aktualität variieren. | Keine hinreichend klare, aktuelle offizielle API-/Speicher-/Weitergabegarantie gefunden. Stabilität und Verfügbarkeit nicht zugesichert. | Allenfalls Vergleichsquelle; nicht für automatischen Primär- oder Ersatzabruf einplanen. |
| Euronext delayed data | Offizielle Post-Trade-Daten der Euronext-Märkte; verzögert um mindestens 15 Minuten; lokale Aktien/ETFs. | Kostenloser Zugang zu verspäteten Handelsdaten; zusätzliche Bedingungen bei Distribution. Kein verifiziertes kostenloses Historien-API für beliebige Wertpapiere. | Vertrauenswürdige Abgleichquelle, aber nicht universell und kein bestätigter Bulk-API-Ersatz. |
| ECB Data Portal | Offizielle tägliche Referenzwechselkurse, keine Wertpapierkurse; Historie ab Euroeinführung. | Öffentliche Zeitreihendaten; Referenzkurse, keine tatsächlich gehandelten Brokerkurse. | Ergänzung für FX-Normalisierung, keine Aktien-/ETF-Kursquelle. |

## Auswahl- und Betriebsregeln

1. Instrumente über ISIN/WKN identifizieren; Börsenplatz und anbieterspezifisches Symbol explizit pflegen. Ein Ticker ist global nicht eindeutig.
2. Yahoo im Prototyp nur für EOD/Historie und eine vom Nutzer kontrollierte private Instanz verwenden. Vor dauerhafter Speicherung und Bereitstellung im Heimnetz Nutzungsbedingungen bzw. ausdrückliche Erlaubnis prüfen.
3. Für produktive automatische Speicherung bevorzugt ein kostenpflichtiges Angebot testen, dessen Vertrag ausdrücklich lokale Speicherung, interne Nutzung und die gewünschte Zahl eigener Heimnetz-Clients abdeckt. Daten nicht öffentlich oder an Dritte weitergeben.
4. Speichern: provider, Börse/Symbol, Kursdatum/-zeit und Zeitzone, Abrufzeit UTC, Währung, Preisart (close, adjusted_close, delayed/latest), Adjustierungsstatus sowie Rohantwort/Hash für Diagnose. Adjusted Close nicht mit unbereinigtem Börsenschlusskurs vermischen.
5. Dividenden/Kapitalmaßnahmen separat und quellengenau speichern; keine Vollständigkeit unterstellen. Pro Wertpapier/Quelle eine Stichprobe gegen Anbieter-/Emittentenangaben durchführen.
6. Polling konservativ takten, 429/5xx mit begrenztem exponentiellem Backoff behandeln, 401/403 nicht endlos wiederholen. Keine parallelen Schlüssel/Accounts zur Limitumgehung.

## Noch zu klären

- CSV mit ISIN/WKN und gewünschte Börsenplätze: erst dann ist die Abdeckung praktisch bewertbar.
- Soll der Heimnetzserver nur einem Nutzer dienen oder weiteren Personen/Clients? Das kann Lizenz-/Displayrechte verändern.
- Gewünschte Aktualität und Budget für einen Datenvertrag.
- Vor Implementierung anhand repräsentativer deutscher und US-Aktien sowie ETFs Quote-, Dividenden- und Symbolabdeckung messen.

## Quellen

- Portfolio Performance: [Preisprovider-Übersicht](https://help.portfolio-performance.info/en/concepts/portfolio-performance-terminology/), [integrierter Provider](https://github.com/portfolio-performance/portfolio-help/blob/master/docs/en/how-to/downloading-historical-prices/portfolioperformance.md), [historische Kurse und Qualitäts-/Lizenzhinweise](https://github.com/portfolio-performance/portfolio-help/blob/master/docs/en/concepts/historical-prices.md), [JSON-Provider und Yahoo-Beispiel](https://help.portfolio-performance.info/en/how-to/downloading-historical-prices/json/).
- Alpha Vantage: [Support/Free-Limit](https://www.alphavantage.co/support/), [PP-Integrationshinweise](https://help.portfolio-performance.info/en/how-to/downloading-historical-prices/alpha-vantage/).
- EODHD: [API Limits](https://eodhd.com/financial-apis/api-limits).
- EODHD: [EOD-Kurshistorie](https://eodhd.com/financial-apis/api-for-historical-data-and-volumes/), [Symbol-/ISIN-Suche](https://eodhd.com/financial-apis/search-api-for-stocks-etfs-mutual-funds).
- EODHD: [Dividenden und Splits](https://eodhd.com/financial-apis/api-splits-dividends), [Free-Tarif mit EOD, Splits und Dividenden](https://eodhd.com/help/plans).
- EODHD: [Verzögerte Notierungen](https://eodhd.com/financial-apis/live-ohlcv-stocks-api), [News und Sentiment inklusive Abrufkosten](https://eodhd.com/financial-apis/stock-market-financial-news-api).
- Finnhub: [Produkt- und Marktabdeckung](https://api.finnhub.io/).
- Leeway: [AGB](https://leeway.tech/en/agb), [FAQ](https://leeway.tech/en/faq).
- SiftingIO: [REST API und Authentifizierung](https://sifting.io/docs/quickstart), [historische Aktienkurse](https://sifting.io/blog/how-to-get-historical-stock-price-data-rest-api), [Pläne und Request-Limits](https://sifting.io/blog/how-market-data-api-pricing-works-buyers-guide-developers).
- Finnhub: [API-Dokumentation](https://finnhub.io/docs/api), [Produkt- und Marktabdeckung](https://api.finnhub.io/).
- DivvyDiary: [Hilfe](https://divvydiary.com/en/help), [Kalender-Export-Funktion](https://divvydiary.com/en/pricing), [Portfolio-Import über Portfolio Performance](https://divvydiary.com/en/blog/7).
- Nasdaq Data Link (Quandl): [API-Dokumentation](https://data.nasdaq.com/docs), [Sharadar Equity Prices (Premium)](https://data.nasdaq.com/databases/SEP/documentation?anchor=sample-data).
- Twelve Data: [Preise](https://twelvedata.com/pricing), [Nutzungsarten](https://support.twelvedata.com/en/articles/5332349-commercial-and-personal-usage), [Trial/Basic-Limits](https://support.twelvedata.com/en/articles/5335783-trial).
- Yahoo: [Yahoo Developer API-Bedingungen](https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/index.html).
- Euronext: [Delayed-Data-Bedingungen](https://www.euronext.com/sites/default/files/stld/terms_and_conditions_for_delayed_data.pdf).

