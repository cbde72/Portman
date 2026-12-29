CREATE TABLE market_prices (
    price_id TEXT PRIMARY KEY,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    as_of TEXT NOT NULL CHECK(length(as_of)=10),
    price_decimal TEXT COLLATE PORTMAN_DECIMAL,
    currency TEXT NOT NULL CHECK(length(trim(currency))>0),
    source TEXT NOT NULL CHECK(length(trim(source))>0),
    fetched_at TEXT NOT NULL CHECK(length(trim(fetched_at))>0),
    completeness TEXT NOT NULL CHECK(completeness IN ('complete','incomplete','unknown')),
    revision INTEGER NOT NULL CHECK(revision>=1),
    CHECK((price_decimal IS NULL AND completeness='unknown') OR
          (price_decimal IS NOT NULL AND portman_is_decimal(price_decimal)=1))
) STRICT;
CREATE UNIQUE INDEX market_prices_source_day ON market_prices(instrument_id,as_of,source);
CREATE INDEX market_prices_as_of ON market_prices(instrument_id,as_of DESC,source);

PRAGMA user_version = 18;
