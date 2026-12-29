ALTER TABLE depot_report_positions ADD COLUMN gain_loss_currency TEXT;
ALTER TABLE depot_report_positions ADD COLUMN accrued_interest_currency TEXT;
ALTER TABLE depot_report_positions ADD COLUMN financial_evidence_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(financial_evidence_json));
PRAGMA user_version = 23;
