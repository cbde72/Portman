ALTER TABLE depot_report_positions ADD COLUMN market_value_decimal TEXT COLLATE PORTMAN_DECIMAL
    CHECK (market_value_decimal IS NULL OR portman_is_decimal(market_value_decimal) = 1);
ALTER TABLE depot_report_positions ADD COLUMN market_value_currency TEXT;
ALTER TABLE depot_report_positions ADD COLUMN purchase_value_decimal TEXT COLLATE PORTMAN_DECIMAL
    CHECK (purchase_value_decimal IS NULL OR portman_is_decimal(purchase_value_decimal) = 1);
ALTER TABLE depot_report_positions ADD COLUMN purchase_value_currency TEXT;
ALTER TABLE depot_report_positions ADD COLUMN gain_loss_decimal TEXT COLLATE PORTMAN_DECIMAL
    CHECK (gain_loss_decimal IS NULL OR portman_is_decimal(gain_loss_decimal) = 1);
ALTER TABLE depot_report_positions ADD COLUMN accrued_interest_decimal TEXT COLLATE PORTMAN_DECIMAL
    CHECK (accrued_interest_decimal IS NULL OR portman_is_decimal(accrued_interest_decimal) = 1);
ALTER TABLE depot_report_positions ADD COLUMN financial_evidence_ids_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(financial_evidence_ids_json));
PRAGMA user_version = 22;
