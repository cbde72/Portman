CREATE TABLE exchange_rates (
    rate_id TEXT PRIMARY KEY,
    base_currency TEXT NOT NULL CHECK(length(base_currency)=3 AND base_currency=upper(base_currency)),
    quote_currency TEXT NOT NULL CHECK(length(quote_currency)=3 AND quote_currency=upper(quote_currency)),
    as_of TEXT NOT NULL CHECK(length(as_of)=10),
    rate_decimal TEXT NOT NULL COLLATE PORTMAN_DECIMAL CHECK(portman_is_decimal(rate_decimal)=1 AND portman_is_decimal_positive(rate_decimal)=1),
    source TEXT NOT NULL CHECK(length(trim(source))>0),
    fetched_at TEXT NOT NULL CHECK(length(trim(fetched_at))>0),
    completeness TEXT NOT NULL CHECK(completeness IN ('complete','incomplete','unknown')),
    revision INTEGER NOT NULL CHECK(revision>=1),
    CHECK(base_currency<>quote_currency)
) STRICT;
CREATE UNIQUE INDEX exchange_rates_source_day ON exchange_rates(base_currency,quote_currency,as_of,source);
CREATE INDEX exchange_rates_pair_day ON exchange_rates(base_currency,quote_currency,as_of DESC,source);

PRAGMA user_version = 19;
