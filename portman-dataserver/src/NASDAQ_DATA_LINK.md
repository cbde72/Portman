# Quandl / Nasdaq Data Link

Nasdaq Data Link offers two API shapes. `quandl_scheduler.py` supports legacy time-series datasets (`/datasets/{database}/{dataset}`) as strings and current Tables API products (`/datatables/{database}/{table}`) as mapping objects. It downloads only rows after the saved date and upserts by date.

Create `data/nasdaq_dataset_map.json` from `nasdaq_dataset_map.example.json` and map each ISIN to a dataset/table code that the account can access. The example uses `SHARADAR/SEP` for AAPL; Nasdaq marks this historical EOD/corporate-actions feed as Premium, so it requires an entitlement. Not every catalog dataset includes prices or is free. The fetcher does not guess dataset codes for the ISIN list.

Set `NASDAQ_DATA_LINK_API_KEY` in `.env`. The same key does not grant access to paid data products automatically. Errors such as HTTP 403 are recorded and the denied dataset is not retried on every daily cycle.

Sources: [Nasdaq Data Link API](https://data.nasdaq.com/), [Sharadar Equity Prices documentation](https://data.nasdaq.com/databases/SEP/documentation?anchor=sample-data), [Nasdaq Data Link Tables API](https://data.nasdaq.com/docs/api).
