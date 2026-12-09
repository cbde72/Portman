# EZB-Wechselkurse

`ecb_fetch.py` lädt die täglichen EZB-Referenzkurse aller veröffentlichten Währungen gegenüber dem Euro aus dem offiziellen SDMX-Datenservice. Der erste Lauf holt die verfügbare Historie (ab 1999); spätere Läufe laden ab dem letzten gespeicherten Datum mit zehn Tagen Überlappung, damit Wochenenden, Feiertage und nachträgliche Korrekturen sicher abgedeckt sind.

Die Datei `data/ecb_fx_rates.json` ist nach Datum und Währung eindeutig. Folgeabrufe starten am Tag nach dem letzten gespeicherten Datum, sodass bereits abgefragte Tage nicht erneut geladen werden. Abruf ist ohne API-Schlüssel möglich. API: `GET /api/fx` oder gefiltert `GET /api/fx?currency=USD`. Der EZB-Kurs ist als Einheiten der Fremdwährung je EUR angegeben.

Quellen: [EZB API-Hilfe](https://data.ecb.europa.eu/help/api/data), [EZB SDMX-Webservice](https://data.ecb.europa.eu/help/getting-data-web-services-sdmx-0).
