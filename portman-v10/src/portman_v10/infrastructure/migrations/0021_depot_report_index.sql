CREATE TABLE depot_report_reconciliations (
    report_id TEXT PRIMARY KEY REFERENCES depot_report_snapshots(report_id) ON DELETE CASCADE,
    expected_quantity_decimal TEXT COLLATE PORTMAN_DECIMAL
        CHECK (expected_quantity_decimal IS NULL OR portman_is_decimal(expected_quantity_decimal) = 1),
    data_revision INTEGER NOT NULL CHECK(data_revision>=1)
) STRICT;
PRAGMA user_version = 21;
