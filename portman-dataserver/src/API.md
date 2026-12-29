# Lokale Portman-API

Die API ist eine read-only REST-Schnittstelle. Sie gibt ausschließlich lokal gespeicherte Daten zurück; eine Abfrage startet keinen externen Abruf. Basis ist `http://<server>:8765/api/v1`. JSON ist das Standardformat. Die Schnittstelle braucht keine API-Authentifizierung und sollte nur im vertrauenswürdigen Heimnetz erreichbar sein.

## Einstieg

- `GET /api/v1` – Einstiegspunkte und Versionsnummer
- `GET /api/v1/docs` – Online-Dokumentation
- `GET /api/v1/openapi.json` – OpenAPI 3.1 Beschreibung
- `GET /api/v1/status` – lokale Datenmengen, letzter Kurstag je Quelle (`latest_date`), Zeitstempel und Dateigrößen
- `GET /api/v1/providers` – Anbieter und vorhandene Datentypen

## Datenabfragen

| Route | Zweck |
|---|---|
| `GET /api/v1/securities?provider=eodhd&q=apple&limit=100&offset=0` | ISIN-Liste, Status, Symbol und Kursanzahl |
| `GET /api/v1/security/US0378331005?provider=sifting` | Gesamter Datensatz einer ISIN bei einem Anbieter |
| `GET /api/v1/prices?isin=US0378331005&provider=sifting&from=2020-01-01&to=2025-12-31` | OHLCV-Kurse mit Datum und optionalem Wochen-/Monatsintervall |
| `GET /api/v1/prices?isin=US0378331005&provider=twelve_data&interval=hourly&limit=1000` | Gespeicherte Twelve-Data-Stundenkerzen (Zeitstempel in UTC; rollierender 30-Tage-Bestand) |
| `GET /api/prices?isin=BTC-USD&provider=yahoo` | Bitcoin-Tageskurse samt aktuellem Yahoo-Preis, sofern verfügbar |
| `GET /api/prices?isin=BTC-EUR&provider=yahoo` | Bitcoin in Euro (seit 21.12.2026); der Tageswert des laufenden Tages ist der aktuelle Kurs und wird bei jedem Lauf erneuert. Portman V10 bewertet Krypto zuerst damit |
| `GET /api/prices?isin=BTC-USD&provider=twelve_data` | Bitcoin-Tageskurse und aktueller Twelve-Data-Preis |
| `GET /api/prices?isin=BTC-USD&provider=coingecko` | Bitcoin-Tageskurse und aktuelle CoinGecko-Notierung |
| `GET /api/v1/data?provider=eodhd&isin=US0378331005&dataset=all` | Alle lokal gespeicherten EODHD-Felder für eine ISIN |
| `GET /api/v1/data?provider=eodhd&dataset=news&limit=100` | EODHD-Nachrichten, optional auf `isin` filterbar |
| `GET /api/v1/data?provider=eodhd&isin=US0378331005&dataset=sentiment` | EODHD-Sentiment |
| `GET /api/v1/data?provider=eodhd&isin=US0378331005&dataset=news_word_weights` | News-Wortgewichte |
| `GET /api/v1/data?provider=eodhd&isin=US0378331005&dataset=actions` | Dividenden und Splits |
| `GET /api/v1/data?provider=finnhub&isin=US0378331005&dataset=live` | Letzte gespeicherte Notierung |
| `GET /api/v1/key-figures?isin=DE0008404005` | Einheitliche Kennzahlen je Wertpapier mit Stichtag: KGV, KBV, KUV, EV/EBITDA, Dividendenrendite, Margen, Eigenkapitalrendite, Verschuldung, Ausschüttungsquote, Wachstum, Entwicklung, Schwankung und größter Rückgang; dazu bis zu fünf Jahresabschlüsse |
| `GET /api/v1/fx?currency=USD&from=2025-01-01` | EZB-Kurse (Einheiten Fremdwährung je EUR) |
| `GET /api/v1/dividends?from=2025-01-01` | DivvyDiary-iCalendar-Ereignisse |
| `GET /api/v1/dividends/outlook?isin=US7561091049` | DivvyDiary je ISIN (öffentliche Wertpapierseite, täglich): Forward-Dividende je Stück (`dividend_rate`, `dividend_currency`), Zahlweise und Termine der letzten 400 Tage samt angekündigter (`forecast` = false) bzw. geschätzter Zahlungen; Beträge als Dezimaltext |
| `GET /api/v1/factsheets/{ISIN}/ter` | TER/Laufende Kosten für eine ISIN; Antwort enthält Stichtag und Quelle |
| `GET /api/v1/factsheets/{ISIN}/distribution` | Ausschüttungsart für eine ISIN; Antwort enthält Stichtag und Quelle |
| `GET /api/v1/holdings` | ETF-Positionslisten mit Quelle, Stichtag und historischer Snapshot-Liste |
| `GET /api/v1/holdings/{ISIN}/positions?limit=100&offset=0` | Einzelpositionen als paginierte JSON-Tabelle; optionale Parameter `as_of` und `q` |
| `POST /api/v1/holdings/combined` | Wie GET, zusätzlich mit Depotpositionen in der Anfrage: JSON mit `rows` (ISIN oder Ticker, Name, Stückzahl, Kurs, Währung), `allocation` (Liste `ISIN:Prozent`, Anteil am Gesamtdepot), `as_of`, `q`, `limit`, `offset`. Stückzahlen und Werte werden nicht gespeichert. |
| `GET /api/v1/depotstand` | Wertpapiere der zuletzt angefragten Depots, nur Kennung und Name. |
| `POST /api/v1/depotstand/pruefen` | Depotpositionen prüfen und vereinheitlichen, ohne sie zu speichern. |
| `GET /api/v1/holdings/combined` | Nach Wertpapier zusammengefasste ETF-Positionen mit gemeinsamer Gewichtung. Standard: ETFs gleich gewichtet; eigene ETF-Anteile durch wiederholte Parameter `allocation=ISIN:Prozent` übergeben. Optional `q`, `limit`, `offset`. |
| `GET /api/v1/holdings/{ISIN}.csv` oder `.xlsx` | Aktuelle lokale Positionsdatei als CSV beziehungsweise Excel herunterladen |
| `GET /api/v1/quality` | Quellenvergleich der letzten 60 Tage: Abweichungen, einzelne Fehlkurse, Sprünge, veraltete Kurse. `affecting_portman` zählt nur, was den heutigen Wert betrifft |
| `GET /api/v1/maintenance` | Vorhandene Sicherungen und automatisch aufgenommene Wertpapiere |
| `GET /api/v1/economy` | Inflation (HVPI Deutschland und Euroraum) und EZB-Leitzinsen |
| `GET /api/v1/earnings` | Nächste Quartalstermine, soweit Alpha Vantage oder Leeway sie nennen |
| `GET /api/v1/backups/{Dateiname}` | Eine Sicherung herunterladen |
| `GET /api/v1/data?provider=all` | Alle gespeicherten Daten aller Anbieter, einschließlich EZB und DivvyDiary |

Bei Listen liefern `limit` (Standard 1000, maximal 5000) und `offset` (Standard 0) Seiten. `from` und `to` sind inklusive und verwenden `YYYY-MM-DD`. Wenn du alle Felder eines Wertpapiers brauchst, verwende `dataset=all`; bei großen Beständen besser einzelne ISINs und Datensätze abfragen.

Unterstützte `provider`-Werte: `yahoo`, `alpha_vantage`, `eodhd`, `leeway`, `finnhub`, `sifting`, `quandl`, `twelve_data`, `coingecko`, `ecb`, `divvydiary` und `all`. CoinGecko benötigt `COINGECKO_API_KEY`. Fehlende oder nicht freigeschaltete Anbieterdaten werden nicht ergänzt; `status` und `dataset_errors` zeigen den gespeicherten Abrufzustand.

## Beispiele

```bash
curl "http://<server-ip>:8765/api/v1/providers"
curl "http://<server-ip>:8765/api/v1/prices?isin=US0378331005&provider=sifting&from=2025-01-01"
curl "http://<server-ip>:8765/api/v1/data?provider=eodhd&isin=US0378331005&dataset=all"
```

```python
import requests

base = "http://<server-ip>:8765/api/v1"
response = requests.get(
    f"{base}/prices",
    params={"isin": "US0378331005", "provider": "sifting", "from": "2025-01-01"},
    timeout=30,
)
response.raise_for_status()
prices = response.json()["data"]
```

Die älteren Routen unter `/api/` bleiben für bestehende Clients verfügbar. Neue Integrationen sollten `/api/v1/` verwenden.

## OpenFIGI

`POST /api/v1/openfigi/mapping` erwartet eine Liste mit 1–100 Objekten, z. B. `[{"idType":"ID_ISIN","idValue":"US0378331005"}]`. Unterstützt werden `ID_ISIN` und `ID_WERTPAPIER` (WKN). Die Antwort ist die OpenFIGI-Liste in Eingabereihenfolge. Der Server cached Ergebnisse 30 Tage, Nichttreffer 7 Tage in `data/openfigi/`; HTTP 429 signalisiert die zentrale Abrufgrenze. Ein optionaler `OPENFIGI_API_KEY` liegt nur in der Serverumgebung. Diese Route ruft bei Cachemiss OpenFIGI auf.

V10 verwendet `PORTMAN_V10_DATASERVER_URL` (Standard `http://gotify:8765`). Sein bisheriger lokaler Symbolcache bleibt erhalten; bei Serverausfall werden auch abgelaufene positive Cacheeinträge verwendet. Der bisherige lokale OpenFIGI-Schlüssel wird nicht an den Dataserver übertragen.


## Marktkapitalisierungen und Stichtag

- `GET /api/v1/market-capitalizations?as_of=2026-12-20` liefert je ISIN den jüngsten gespeicherten Wert in EUR bis einschließlich des Stichtags. Optional `&isin=US0378331005`.
- Die Antwort enthält Quellenkennung, Datenstand, ggf. USD-Wert und EZB-Wechselkursdatum sowie `last_run` des Tagesabrufs. Vor der ersten gespeicherten Bewertung fehlen die betreffenden ISINs in der Antwort.
- Historische Tages-Snapshots liegen in `data/market_capitalizations.sqlite`. Alte JSON-Snapshots werden bei der Ersteinrichtung übernommen. Die Fundamentaldaten-API enthält weiterhin den ursprünglichen Datenbestand zur Kompatibilität.

- Historischer Import: Jahresendwerte 2014–2025 aus dem datierten CompaniesMarketCap-Archiv (Zuordnung über exaktes Börsenkürzel und normalisierten Firmennamen). Zwischen Jahresenden liefert die API den zuletzt verfügbaren Jahresendwert mit seinem ursprünglichen Datenstand. Die Abdeckung ist geringer als bei den täglichen Snapshots.

## Historische Fondspositionen

- `GET /api/v1/holdings?as_of=2025-12-31` und `GET /api/v1/holdings/combined?as_of=2025-12-31` verwenden je Fonds die letzte Positionsliste am oder vor dem gewählten Stichtag. Ein Bestand mit späterem Datum wird ausgeschlossen.
- Beim Depotimport kann `is_fund: true` einen Fonds markieren, auch wenn seine ISIN noch im Positionskatalog fehlt. Fehlende Fondsbestände stehen in `unresolved_funds`; ihr Gewicht verbleibt in der nicht aufgelösten Restposition.
- Berichte werden mit `install_historical_holdings.py` aus geprüften ISIN- und Gewichtslisten ergänzt. Bereits vorhandene Stichtage werden übersprungen.

## Manueller Yahoo-Onlineabruf

`POST /api/v1/yahoo/refresh` ruft alle hinterlegten Yahoo-Symbole sequenziell ab. Der jeweils letzte tatsächliche Kurszeitpunkt und die Kurswährung werden mitgespeichert; abgeschlossene Tageshistorien bleiben separat. Die Antwort enthält Gesamtzahl, erfolgreiche Abrufe, aktuelle Handelstage und Fehler. Während ein automatischer oder manueller Abruf läuft, lehnt ein weiterer Start mit HTTP `409` ab.

Bei Serverstart mit `--auto-fetch` läuft dieser Abruf automatisch stündlich, jeweils eine Stunde nach dem Ende des vorherigen Laufs. Neue Notierungen werden dauerhaft und ohne doppelte Zeitstempel an `data/yahoo_hourly_quote_history.json` angehängt. Dieser Verlauf speichert je ISIN Kurs, Währung, Symbol, Kursdatum, UTC-Zeitpunkt und Quelle sowie den letzten Abrufstatus. Fehler werden beim nächsten Lauf erneut versucht. Es werden nur von Yahoo gelieferte Notierungen gespeichert; bei geschlossenem Markt entsteht nicht zwingend ein neuer Stundenwert.

`GET /api/v1/quotes/overview` liefert die Daten für die Kachelansicht `/kurse`: `cards` enthält pro Wertpapier Stammdaten, letzte Notierung, Änderung zum vorherigen gespeicherten Wert, Anzahl der Historieneinträge und Status. `run` beschreibt Fortschritt und Zeitplanung; `last_run` fasst den letzten Lauf zusammen. `GET /api/v1/prices` liefert die zuletzt abgerufene Yahoo-Notierung weiterhin als `live_quote`.

Für fehlende Fonds-Rücknahmepreise aus belegter separater Quelle steht der Provider `fonds_nav` zur Verfügung. Am 18.12.2026 fehlende Yahoo-Schlusskurse wurden aus dem verifizierten `previousClose`-Feld ergänzt und mit `source=yahoo_previous_close` gekennzeichnet. Bei späterer Lieferung des vollständigen Tagesdatensatzes wird dieser übernommen.

### Fonds-Rücknahmepreise (fonds_nav)

AriDeka CF (DE0008474511) wird täglich über den offiziellen Deka-Preisexport aktualisiert. Der erste Abruf lädt die veröffentlichten Tageswerte ab Fondsauflage (05.02.1962) in zeitlich begrenzten Blöcken; spätere Läufe importieren eine überlappende Historie und ergänzen die Werte nach Datum. Die Kurse stehen über `GET /api/v1/prices?isin=DE0008474511&provider=fonds_nav` zur Verfügung. Originalwährung und Originalpreis bleiben je Beobachtung erhalten. DEM-Preise werden mit dem amtlichen Festkurs 1 EUR = 1,95583 DEM in EUR umgerechnet. Es handelt sich um Anteilpreise ohne Anpassung um Ausschüttungen; `adjusted_close` bleibt unbekannt.

Ein vollständiger Neuimport ist mit `python fonds_nav_scheduler.py --backfill` möglich. Quelle: https://www.deka.de/privatkunden-legacy/fondsprofil?fl=1&id=DE0008474511
