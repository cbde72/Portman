CREATE TABLE balance_index_series (
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    asset_key TEXT NOT NULL,
    currency TEXT,
    instrument_id TEXT REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    PRIMARY KEY(account_id, asset_key),
    CHECK ((currency IS NOT NULL AND instrument_id IS NULL AND asset_key = 'CURRENCY:' || currency) OR
           (currency IS NULL AND instrument_id IS NOT NULL AND asset_key = 'INSTRUMENT:' || instrument_id))
) STRICT;
INSERT INTO balance_index_series(account_id,asset_key,currency,instrument_id)
SELECT DISTINCT account_id,asset_key,currency,instrument_id FROM balance_index;
CREATE INDEX balance_index_revision ON balance_index(data_revision);
CREATE TRIGGER balance_index_series_insert AFTER INSERT ON balance_index
BEGIN
    INSERT OR IGNORE INTO balance_index_series(account_id,asset_key,currency,instrument_id)
    VALUES(NEW.account_id,NEW.asset_key,NEW.currency,NEW.instrument_id);
END;
CREATE TRIGGER balance_index_series_delete AFTER DELETE ON balance_index
WHEN NOT EXISTS (SELECT 1 FROM balance_index WHERE account_id=OLD.account_id AND asset_key=OLD.asset_key)
BEGIN
    DELETE FROM balance_index_series WHERE account_id=OLD.account_id AND asset_key=OLD.asset_key;
END;
PRAGMA user_version = 13;
