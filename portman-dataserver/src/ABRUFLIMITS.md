# Abruflimits der Anbieter

Stand: 29. Dezember 2026. Alle Fetcher mit Schlüssel buchen jede Anfrage vor dem Senden im gemeinsamen Kontingent (`api_budget.py`). Der Stand liegt in `data/api_budget.json` und übersteht Neustarts. Auch fehlgeschlagene Anfragen zählen.

| Anbieter | Tarifgrenze (kostenlos) | Eingestellt | Quelle |
|---|---|---|---|
| Alpha Vantage | 25 je Tag | 24 je Tag | Antwort der API |
| EODHD | 20 je Tag | 20 je Tag | [API Limits](https://eodhd.com/financial-apis/api-limits) |
| Leeway | 50 Einheiten je Tag (Dividenden 2, Fundamentaldaten 10) | 50 Einheiten je Tag | [Leeway](https://leeway.tech/api-doc/general), geprüft 28.12.2026 |
| Twelve Data | 800 je Tag, 8 je Minute | 780 je Tag, 8 je Minute | [Trial/Basic](https://support.twelvedata.com/en/articles/5335783-trial) |
| Tiingo | 1.000 je Tag, 50 je Stunde | 950 je Tag, 48 je Stunde | [Produktseite](https://api.tiingo.com/products/iex-api) |
| Financial Modeling Prep | 250 je Tag | 240 je Tag | nur Drittquellen |
| Marketstack | 100 je Monat, jedes Symbol zählt einzeln | 95 je Monat, 3 je Tag | [FAQ](https://marketstack.com/faq) |
| Finnhub | je Minute | 55 je Minute | bisherige Einstellung, nicht erneut belegt |
| SiftingIO | 10.000 je Monat, 60 je Minute | 9.500 je Monat, 300 je Tag, 55 je Minute | nur Drittquelle |
| CoinGecko Demo | 10.000 je Monat, 30 je Minute | 9.500 je Monat, 25 je Minute | [Preise](https://www.coingecko.com/en/api/pricing) |

Tages- und Stundengrenzen gelten gleitend über 24 Stunden bzw. 60 Minuten. Minutengrenzen wartet der Abruf ab; bei Stunden-, Tages- und Monatsgrenzen endet der Lauf, und der nächste beginnt mit den am längsten nicht geprüften Wertpapieren. Meldet ein Anbieter HTTP 429, ruht er eine bis 24 Stunden.

Der Verbrauch steht unter `GET /api/v1/status` im Feld `limits`.

Yahoo nennt keine Grenze. Der Kennzahlenabruf (`key_figures_scheduler.py`) stellt je Wertpapier zwei Anfragen alle sieben Tage mit 1,5 Sekunden Pause und endet bei HTTP 429.

## Vollständigkeit

- **Überlappung:** Tageskurse werden immer für die letzten zehn Tage mitgelesen und ersetzt. Früher begann der Abruf am Tag nach der letzten Prüfung; ein Lauf vor Börsenschluss ließ den Schlusskurs dieses Tages dauerhaft aus oder behielt einen Zwischenstand.
- **Frühere Lücken:** Tiingo, Twelve Data, FMP, Sifting und EODHD lesen je Wertpapier einmalig die ganze verfügbare Reihe neu.
- **Nicht unterstützte Symbole:** Lehnt ein Anbieter ein Symbol ab (HTTP 400, 402, 403, 404), fragt der Abruf es bei Tiingo, Twelve Data und FMP erst nach sieben Tagen erneut an. Finnhub-Datenarten ohne Zugang ruhen 30 Tage.
- **Verteilung (29.12.2026):** Wertpapiere, für die mindestens zwei der Quellen Tiingo, Twelve Data, SiftingIO und FMP aktuelle Kurse liefern, fragen Alpha Vantage, EODHD und Leeway nur noch alle 30 Tage ab. Das freie Kontingent geht an die übrigen: Alpha Vantage 17 tägliche Reihen je Lauf (abgelehnte Symbole ruhen 30 Tage), EODHD alle drei Tage, Leeway alle zwei Tage.
- **Quartalstermine:** Alpha Vantage ein Aufruf je Woche, Leeway bis zu zehn Wertpapiere je Lauf.
- **EODHD:** Kurse zuerst (je Papier etwa alle drei Tage), danach Ausschüttungen und Splits (alle 30 Tage). Nachrichten und Stimmungswerte kosten je zehn Aufrufe und laufen nur, wenn sonst nichts fällig ist.
- **Alpha Vantage:** Der kostenlose Abruf liefert rund 100 Tage; ältere gespeicherte Kurse bleiben jetzt erhalten.
- **Marketstack:** je Tag drei Wertpapiere im Wechsel.
- **Neustart:** Abgeschlossene Läufe stehen in `data/fetch_last_runs.json`. Nach einem Neustart läuft nur, was fällig ist.
