# Lokale Portman-API

Die API ist eine read-only REST-Schnittstelle. Sie gibt ausschließlich lokal gespeicherte Daten zurück; eine Abfrage startet keinen externen Abruf. Basis ist `http://<server>:8765/api/v1`. JSON ist das Standardformat. Die Schnittstelle braucht keine API-Authentifizierung und sollte nur im vertrauenswürdigen Heimnetz erreichbar sein.

## Einstieg

- `GET /api/v1` – Einstiegspunkte und Versionsnummer
- `GET /api/v1/docs` – Online-Dokumentation
- `GET /api/v1/openapi.json` – OpenAPI 3.1 Beschreibung
- `GET /api/v1/status` – lokale Datenmengen, Zeitstempel und Dateigrößen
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
| `GET /api/v1/fx?currency=USD&from=2025-01-01` | EZB-Kurse (Einheiten Fremdwährung je EUR) |
| `GET /api/v1/dividends?from=2025-01-01` | DivvyDiary-iCalendar-Ereignisse |
| `GET /api/v1/dividends/outlook?isin=US7561091049` | DivvyDiary je ISIN (öffentliche Wertpapierseite, täglich): Forward-Dividende je Stück (`dividend_rate`, `dividend_currency`), Zahlweise und Termine der letzten 400 Tage samt angekündigter (`forecast` = false) bzw. geschätzter Zahlungen; Beträge als Dezimaltext |
| `GET /api/v1/factsheets/{ISIN}/ter` | TER/Laufende Kosten für eine ISIN; Antwort enthält Stichtag und Quelle |
| `GET /api/v1/factsheets/{ISIN}/distribution` | Ausschüttungsart für eine ISIN; Antwort enthält Stichtag und Quelle |
| `GET /api/v1/holdings` | ETF-Positionslisten mit Quelle, Stichtag und historischer Snapshot-Liste |
| `GET /api/v1/holdings/{ISIN}/positions?limit=100&offset=0` | Einzelpositionen als paginierte JSON-Tabelle; optionale Parameter `as_of` und `q` |
| `GET /api/v1/holdings/combined` | Nach Wertpapier zusammengefasste ETF-Positionen mit gemeinsamer Gewichtung. Standard: ETFs gleich gewichtet; eigene ETF-Anteile durch wiederholte Parameter `allocation=ISIN:Prozent` übergeben. Optional `q`, `limit`, `offset`. |
| `GET /api/v1/holdings/{ISIN}.csv` oder `.xlsx` | Aktuelle lokale Positionsdatei als CSV beziehungsweise Excel herunterladen |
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
