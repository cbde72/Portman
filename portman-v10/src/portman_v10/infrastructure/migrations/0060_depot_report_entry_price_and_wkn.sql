-- Preserve printed per-unit entry prices and the WKN stated alongside a report position.
ALTER TABLE depot_report_positions ADD COLUMN entry_price_decimal TEXT COLLATE PORTMAN_DECIMAL
    CHECK (entry_price_decimal IS NULL OR portman_is_decimal(entry_price_decimal) = 1);
ALTER TABLE depot_report_positions ADD COLUMN entry_price_currency TEXT;
ALTER TABLE depot_report_positions ADD COLUMN security_wkn TEXT;
ALTER TABLE depot_report_positions ADD COLUMN parser_position_id TEXT;
PRAGMA user_version = 60;
